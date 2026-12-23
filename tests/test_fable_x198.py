import unittest

import direct_run

import pathlib
from pathlib import Path
import runpy
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import questions as q


def test_x198_old_python_gets_a_clear_message(tmp_path, monkeypatch):
    source = tmp_path / "packets"
    source.mkdir()
    (source / "a.md").write_text(
        q.meaning_packet.MARKER + "\n\n## Code chosen for this report, most relevant first\n\n"
        "### a.py lines 1-1\n    1  limit = 300\n", encoding="utf8")
    new_job = tmp_path / "job"
    old_job = tmp_path / "packed"
    old_job.mkdir()
    (old_job / "manifest.json").write_text("{}", encoding="utf8")
    script = str(Path(q.__file__).resolve())

    def missing(self, *other):
        raise AttributeError("'PosixPath' object has no attribute 'is_relative_to'")

    def run(*argv):
        # Python 3.8 is simulated only while the script runs, so pytest itself never sees the patches.
        with monkeypatch.context() as patch:
            patch.setattr(sys, "argv", [script, *map(str, argv)])
            patch.setattr(sys, "version_info", (3, 8, 10, "final", 0))
            patch.setattr(pathlib.PurePath, "is_relative_to", missing)
            try:
                runpy.run_path(script, run_name="__main__")
            except (AttributeError, SystemExit) as exc:
                return type(exc).__name__, str(exc)
        return "returned", ""

    results = [run("pack", source, new_job), run("check", source, old_job, "--root", tmp_path)]

    for kind, message in results:
        assert kind == "SystemExit", message
        assert "needs Python 3.9" in message
    assert not new_job.exists()


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
