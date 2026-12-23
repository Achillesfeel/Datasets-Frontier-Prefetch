"""X128: SIGTERM and SIGHUP save the index before they end a build. Real signals, raised in child processes."""

try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import json
import subprocess
import sys
from pathlib import Path

scripts = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
sys.path.insert(0, str(scripts))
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


def test_x128_signals_save_the_index_first(tmp_path):
    def run(name, mode):
        work = tmp_path / (name + mode)
        work.mkdir()
        p = subprocess.run([sys.executable, "-c", CHILD, str(scripts), str(work), name, mode], capture_output=True, text=True, timeout=60)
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


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
