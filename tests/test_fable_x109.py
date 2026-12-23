"""X109: off Windows ':' and a backslash are name characters, so an indexed file with one must be readable.

Linux and macOS use real files. Windows cannot hold the names, so there a stand-in root maps them to real files.
"""

import unittest

import direct_run

import os
import sys
import types
from collections import Counter
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import holder  # noqa: E402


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


def test_x109_indexed_posix_names_are_readable(tmp_path, monkeypatch):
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


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
