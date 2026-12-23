import unittest

import direct_run

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import questions


def older_job(tmp_path, monkeypatch, bound):
    """Pack a packet holding a lone CR the way an older release did, and save one answer for it."""
    root, source, job = tmp_path / "project", tmp_path / "packets", tmp_path / "job"
    (root / "src").mkdir(parents=True)
    source.mkdir()
    (root / "src" / "app.py").write_bytes(b"def total():\n    return 41 + 1\n")
    body = (questions.meaning_packet.MARKER + "\nReport: progress\rbar is wrong\n"
            "\n## Code chosen for this report, most relevant first\n"
            "\n### src/app.py lines 1-2\n    1  def total():\n    2      return 41 + 1\n")
    (source / "one.md").write_bytes(body.encode("utf8"))
    with monkeypatch.context() as m:
        m.setattr(questions, "read_packet", lambda folder, name: questions.read(folder, name))
        assert questions.main(["pack", str(source), str(job)]) == 0
    if not bound:
        path = job / "manifest.json"
        groups = json.loads(path.read_text(encoding="utf8"))
        for tasks in groups.values():
            for task in tasks:
                del task["batch_sha256"]
        path.write_text(json.dumps(groups), encoding="utf8")
    out = job / "out"
    out.mkdir()
    receipt = {"packet": "batch-0001.md", "answer": "batch-0001.answer.md", "ok": True}
    (out / "results.jsonl").write_text(json.dumps(receipt) + "\n", encoding="utf8")
    reply = {"id": 1, "status": "complete", "answer": "It adds one.", "file": "src/app.py",
             "line": 2, "quote": "return 41 + 1"}
    (out / "batch-0001.answer.md").write_text(json.dumps([reply]), encoding="utf8")
    return root, source, job


def run_check(root, source, job, capsys):
    capsys.readouterr()
    code = questions.main(["check", str(source), str(job), "--root", str(root)])
    return code, json.loads(capsys.readouterr().out)["results"][0]


@pytest.mark.parametrize("bound", [True, False])
def test_untouched_older_packet_is_accepted(tmp_path, monkeypatch, capsys, bound):
    root, source, job = older_job(tmp_path, monkeypatch, bound)
    code, row = run_check(root, source, job, capsys)
    assert row["status"] == "quote_checked", row
    assert code == 0


@pytest.mark.parametrize("bound", [True, False])
def test_changed_packet_is_refused_with_advice(tmp_path, monkeypatch, capsys, bound):
    root, source, job = older_job(tmp_path, monkeypatch, bound)
    path = source / "one.md"
    path.write_bytes(path.read_bytes().replace(b"is wrong", b"is right"))
    code, row = run_check(root, source, job, capsys)
    assert code == 1
    assert row["status"] == "invalid"
    assert "changed; pack it again" in row["reason"]
    assert "pack it again" in row["reason"]


if __name__ == "__main__":        # it uses pytest's own marks or fixtures
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
