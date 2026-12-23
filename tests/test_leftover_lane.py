import unittest

import direct_run

import importlib
import json
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
lane = importlib.import_module("lane")

# Stands in for holder.py keep: never live, and ends by itself if a test fails.
KEEPER = ("import os, sys, time\n"
          "end = time.time() + 90\n"
          "while time.time() < end and not os.path.exists(sys.argv[1]):\n"
          "    time.sleep(0.1)\n")
OPENER = ("import importlib, sys\n"
          "sys.path.insert(0, sys.argv[1])\n"
          "t = importlib.import_module(sys.argv[2])\n"
          "t.fake(sys.argv[5])\n"
          "sys.exit(t.lane.main(['open', sys.argv[3], sys.argv[4]]))\n")


def fake(stop, put=setattr, started=None):
    """No model and no index build; the holder is KEEPER. started: gets each holder process."""
    def run(cmd, **kw):
        if any(str(c).endswith("index.py") for c in cmd):
            return subprocess.CompletedProcess(cmd, 0)
        return subprocess.run(cmd, **kw)

    def popen(cmd, **kw):
        proc = subprocess.Popen([sys.executable, "-c", KEEPER, str(stop)], **kw)
        if started is not None:
            started.append(proc)
        return proc
    put(lane, "missing", lambda model: ([], "model"))
    put(lane, "subprocess", SimpleNamespace(**{**vars(subprocess), "run": run, "Popen": popen}))


def state(folder):
    info = lane.read_lane(folder)
    return info and info.get("state")


def folders(tmp_path):
    root, folder = tmp_path / "root", tmp_path / "lane"
    root.mkdir()
    folder.mkdir()
    (root / "a.txt").write_text("some words\n", encoding="utf-8")
    return root, folder


def test_killed_open_can_be_seen_and_closed(tmp_path, capsys):
    root, folder = folders(tmp_path)
    stop = tmp_path / "stop"
    here = Path(__file__).resolve()
    opener = subprocess.Popen([sys.executable, "-c", OPENER, str(here.parent), here.stem, str(root), str(folder), str(stop)],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        end = time.monotonic() + 60
        while not (folder / "holder.log").exists() and opener.poll() is None and time.monotonic() < end:
            time.sleep(0.05)
        end = time.monotonic() + 10
        while state(folder) is None and time.monotonic() < end:
            time.sleep(0.05)
        assert state(folder) == "opening"
        pid = lane.read_lane(folder)["holder_pid"]

        capsys.readouterr()
        assert lane.main(["status", str(folder)]) == 0
        assert json.loads(capsys.readouterr().out)["state"] == "opening"
        assert lane.main(["close", str(folder)]) == 3
        assert "still running" in json.loads(capsys.readouterr().out)["error"]
        assert state(folder) == "opening"
        assert not lane.has_ended(pid, None)

        opener.kill()
        opener.wait()
        end = time.monotonic() + 10
        while time.monotonic() < end:
            with lane.opening(folder) as mine:
                if mine:
                    break
            time.sleep(0.05)
        assert not lane.has_ended(pid, None)

        assert lane.main(["open", str(root), str(folder)]) == 3
        assert "close it first" in json.loads(capsys.readouterr().out)["error"]
        assert lane.main(["close", str(folder)]) == 0
        assert json.loads(capsys.readouterr().out)["holder_stopped"] is True
        assert state(folder) == "closed"
        assert lane.wait_for_keeper(pid) is True
    finally:
        stop.write_text("", encoding="utf-8")
        if opener.poll() is None:
            opener.kill()
        opener.wait()


@pytest.mark.parametrize("before", [None, "closed"])
def test_interrupted_open_leaves_the_lane_as_it_was(tmp_path, monkeypatch, before):
    root, folder = folders(tmp_path)
    stop = tmp_path / "stop"
    if before:
        lane.write_lane(folder, {"root": str(root.resolve()), "state": before})
    holders = []
    fake(stop, monkeypatch.setattr, holders)
    seen, real_sleep = [], time.sleep

    def sleep(seconds):
        if not seen:
            seen.append(state(folder))
            raise KeyboardInterrupt
        real_sleep(seconds)
    monkeypatch.setattr(lane, "time", SimpleNamespace(**{**vars(time), "sleep": sleep}))
    try:
        with pytest.raises(KeyboardInterrupt):
            lane.main(["open", str(root), str(folder)])
        ended = [proc.poll() is not None for proc in holders]     # read before the stop file can end the holder
    finally:
        stop.write_text("", encoding="utf-8")
        for proc in holders:
            proc.wait(timeout=30)
    assert ended == [True]                    # no lane record names the holder, so open itself must have stopped it
    assert seen == ["opening"]
    assert state(folder) == before


def test_long_line_refuses_only_findings_near_it(tmp_path, monkeypatch, capsys):
    root, folder = folders(tmp_path)
    lines = [f"filler words {n}" for n in range(1, 21)]
    lines[9] = "x" * 200
    (root / "notes.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    lane.write_lane(folder, {"root": str(root.resolve()), "state": "open"})
    findings = tmp_path / "findings.tsv"
    findings.write_text("".join(f"notes.txt\t{n}\tfiller words {n}\n" for n in (1, 9, 20)), encoding="utf-8")
    monkeypatch.setattr(lane, "LINE_MAX", 50)
    assert lane.main(["check", str(folder), str(findings), "--out", str(tmp_path / "out.tsv")]) == 5
    results = json.loads(capsys.readouterr().out)["results"]
    assert [r["verdict"] for r in results] == ["CONFIRMED", "NOT CONFIRMED", "CONFIRMED"]
    assert results[1]["note"] == "refused: a line is too long to read"


if __name__ == "__main__":        # it uses pytest's own marks or fixtures
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
