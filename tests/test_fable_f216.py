import unittest

import direct_run

import importlib.util
from pathlib import Path
import subprocess
import sys
import time

script = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts/prefetch.py"
spec = importlib.util.spec_from_file_location("prefetch", script)
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)

PAGES = 100
FAKE_GH = (
    "import sys, time\n"
    f"for _ in range({PAGES}):\n"
    "    sys.stdout.write('x' * 1000)\n"
    "    sys.stdout.flush()\n"
    "    with open(sys.argv[1], 'a') as log:\n"
    "        log.write('p')\n"
    "    time.sleep(0.02)\n"
)


def test_f216_paginate_stops_gh_at_max_bytes(tmp_path, monkeypatch):
    log = tmp_path / "pages.log"
    real_popen, started = subprocess.Popen, []

    def fake_popen(command, **kwargs):
        assert "--paginate" in command
        started.append(real_popen([sys.executable, "-c", FAKE_GH, str(log)], **kwargs))
        return started[-1]

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    row = batch.read_one("gh", "repos/org/project/issues", None, max_bytes=2500, paginate=True,
                         deadline_at=time.monotonic() + 60)
    # the fault: gh was left running after the cap, still asking for pages
    assert [proc.poll() is not None for proc in started] == [True], "gh was still running when read_one returned"
    pages = len(log.read_text())
    assert row["ok"] is False and row["exit"] == 1
    assert "exceeds --max-bytes 2500" in row["error"]
    # the fault: gh ran on to the last page after the cap was passed
    assert pages < PAGES // 2, f"gh produced {pages} of {PAGES} pages after the cap was passed"
    assert "at least" in row["error"] and "lower bound" in row["error"]
    assert 2500 < row["bytes"] < PAGES * 1000


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
