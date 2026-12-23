import unittest

import direct_run

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import lane


def test_h118_check_leaves_a_silent_or_foreign_holder(tmp_path, monkeypatch, capsys):
    root, other, folder = tmp_path / "root", tmp_path / "other", tmp_path / "lane"
    root.mkdir()
    other.mkdir()
    (folder / "index").mkdir(parents=True)
    for name in ("a.txt", "b.txt"):
        (root / name).write_text("alpha\n", encoding="utf-8")
    (folder / "LANE.json").write_text(json.dumps({"root": str(root), "state": "open", "held": True}), encoding="utf-8")
    findings = tmp_path / "findings.tsv"
    n = lane.ASK_AT_ONCE

    def check(rows, live_root, answer):
        calls = []

        def fake(lane_dir, path, payload):
            calls.append(path)                        # list.append is safe between threads
            return answer(path, payload)
        monkeypatch.setattr(lane, "ask_holder", fake)
        (folder / "index" / "LIVE.json").write_text(json.dumps({"root": str(live_root)}), encoding="utf-8")
        findings.write_text(rows, encoding="utf-8")
        lane.main(["check", str(folder), str(findings), "--out", str(tmp_path / "out.tsv")])
        return calls, json.loads(capsys.readouterr().out)["results"]

    yes = {"confirmed": True, "found": True, "on_that_exact_line": True}

    # Silent: one batch and one status call, then the disk. Before the fix all 40 findings were asked.
    calls, got = check("a.txt\t1\talpha\n" * 40, root, lambda path, payload: None)
    assert calls == ["/confirm"] * n + ["/status"]
    assert [(r["how"], r["verdict"]) for r in got] == [("disk", "CONFIRMED")] * 40

    # It fails a whole batch but still gives its status (refusals, or a short busy spell): it is asked again.
    def refuses_b(path, payload):
        return None if payload.get("path") == "b.txt" else yes
    calls, got = check("b.txt\t1\talpha\n" * n + "a.txt\t1\talpha\n" * 12, root, refuses_b)
    assert [r["how"] for r in got] == ["disk"] * n + ["holder"] * 12
    assert calls.count("/confirm") == n + 12 and calls.count("/status") == 1

    # A holder over another root would confirm words this root does not have: it is not asked.
    calls, got = check("a.txt\t1\tbeta\n", other, lambda path, payload: yes)
    assert calls == []
    assert [(r["how"], r["verdict"]) for r in got] == [("disk", "NOT CONFIRMED")]


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
