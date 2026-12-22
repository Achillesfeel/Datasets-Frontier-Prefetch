import unittest

import direct_run

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count


def test_h072_tuning_ranks_unrounded_rate(tmp_path, monkeypatch, capsys):
    root, index = tmp_path / "tree", tmp_path / "index"
    root.mkdir()
    for i in range(2000):                      # same size, different content: all need a hash
        (root / f"f{i:04d}.txt").write_text(f"{i:08d}", encoding="utf-8")
    now = [0.0]
    # seconds each tuning run of 500 files appears to take: 2.0, 2.4, 2.3 and 1.6 files/s
    cost = {1: 250.0, 4: 500 / 2.4, 8: 500 / 2.3, 16: 312.5}
    used = []

    class Pool(ThreadPoolExecutor):
        def __init__(self, threads):
            super().__init__(threads)
            self.threads = threads
            used.append(threads)

        def __exit__(self, *exc):
            result = super().__exit__(*exc)
            now[0] += cost[self.threads]
            return result

    monkeypatch.setattr(count, "ThreadPoolExecutor", Pool)
    monkeypatch.setattr(count, "time", SimpleNamespace(perf_counter=lambda: now[0]))
    monkeypatch.setattr(sys, "argv", ["count.py", "build", str(root), str(index), "--meter", "0"])
    count.main()
    out = capsys.readouterr().out
    assert "tuning (files/s, MB/s) by readers:" in out
    assert used[:4] == [1, 4, 8, 16]
    # every rate rounds to 2 files/s; the fastest measured setting (4 readers) must still win
    assert "-> 4 readers" in out, out
    assert used[-1] == 4


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
