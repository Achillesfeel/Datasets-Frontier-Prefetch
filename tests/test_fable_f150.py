try:
    import numpy  # noqa: F401  loaded before any patch of sys.modules: dropped from there, it cannot load twice in one process
except ImportError:
    numpy = None
import unittest

import direct_run

import json
from pathlib import Path
import shutil
import subprocess
import sys

scripts = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
sys.path.insert(0, str(scripts))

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


def test_f150_status_and_help_load_no_sibling_modules(tmp_path):
    def run(*args):
        return subprocess.run([sys.executable, *args], cwd=tmp_path, capture_output=True, text=True, timeout=60)

    shutil.copy(scripts / "index.py", tmp_path / "index.py")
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


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
