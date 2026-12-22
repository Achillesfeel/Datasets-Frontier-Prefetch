import unittest

import direct_run

import json
import os
from pathlib import Path
import signal
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


class Keep:
    """Stands in for `holder.py keep`, already killed and collected."""
    pid = 4242

    def poll(self):
        return -9


def test_x141_zombie_group_counts_as_stopped(tmp_path, monkeypatch):
    # A fake Linux /proc: the group 4242 holds only zombies that nothing collects; process 1 is alive in its own group.
    proc_dir = tmp_path / "proc"
    stats = {1: "1 (sleep) S 0 1 1 0 -1 4194560", 4243: "4243 (python3) Z 1 4242 4242 0 -1 4228300",
             4244: "4244 (a b) c) Z 1 4242 4242 0 -1 4228300"}
    for pid, stat in stats.items():
        (proc_dir / str(pid)).mkdir(parents=True)
        (proc_dir / str(pid) / "stat").write_text(stat + "\n", encoding="utf-8")
    (proc_dir / "self").mkdir()
    note = tmp_path / "LIVE.json"
    note.write_text(json.dumps({"pid": 4243}), encoding="utf-8")
    live_stat = os.path.join(str(proc_dir), "4245")
    kills = []
    with monkeypatch.context() as m:
        m.setattr(lane, "PROC", str(proc_dir), raising=False)
        m.setattr(lane, "KILL_WAIT", 0.3)
        m.setattr(lane, "live_note", lambda _lane: note)
        m.setattr(signal, "SIGKILL", 9, raising=False)
        # As Linux does while a group still holds a zombie: the signal goes on succeeding.
        m.setattr(os, "killpg", lambda group, sig: kills.append(group), raising=False)
        m.setattr(os, "kill", lambda pid, sig: None)
        m.setattr(os, "name", "posix")
        left = lane.stop_tree(Keep())
        lane.drop_dead_note(str(tmp_path))
        # One member still running: the group is not stopped, as before.
        os.mkdir(live_stat)
        with open(os.path.join(live_stat, "stat"), "w", encoding="utf-8") as fh:
            fh.write("4245 (python3) R 1 4242 4242 0 -1 4194304\n")
        still = lane.stop_tree(Keep())
    assert kills and set(kills) == {4242}
    assert left == [], "a group of zombies only was reported as not confirmed stopped"
    assert not note.exists(), "LIVE.json naming a zombie holder was left to refuse the next open"
    assert still == [4242]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
