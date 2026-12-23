"""H104: a STOP made during start-up is honoured, and the meter times only the read and embed phase."""

try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import os
import runpy
import sys
import time
from pathlib import Path
from types import SimpleNamespace

scripts = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
sys.path.insert(0, str(scripts))


def test_h104_startup_stop_and_meter_clock(tmp_path, monkeypatch, capsys):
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
        runpy.run_path(str(scripts / "index.py"), run_name="__main__")
        lines = capsys.readouterr().out.splitlines()
        assert lines[-1].startswith(why), moment
        assert not (out / "STOP").exists()             # honoured or left over, it is used up
        assert lines[-2].split("s files")[0].strip() == "10"      # only the 10 s after the reader started


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
