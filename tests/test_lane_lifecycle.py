"""Independent checks for hand-off and shutdown. No paid APIs or ONNX runtime."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
sys.path.insert(0, str(SCRIPTS))
import lane  # noqa: E402


class Handoff(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name)

    def compare(self, a, b):
        first, second = self.path / "a.tsv", self.path / "b.tsv"
        first.write_text(a, encoding="utf-8")
        second.write_text(b, encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            return lane.main(["compare", str(first), str(second)])

    def test_compare_keeps_different_quotes_distinct(self):
        a = "app.py\t8\tCONFIRMED\tyes\treturn value\tdisk\n"
        b = "app.py\t8\tCONFIRMED\tyes\treturn other\tholder\n"
        self.assertEqual(self.compare(a, b), lane.EXIT_DIFFER)
        self.assertEqual(self.compare(a, a.replace("disk", "holder")), 0)

    def test_duplicate_locations_cannot_mask_a_disagreement(self):
        first = "app.py\t8\ttrue\napp.py\t8\tfalse\n"
        last = "app.py\t8\tfalse\n"
        self.assertNotEqual(self.compare(first, last), 0)
        self.assertEqual(self.compare(first, first), 0)

    def test_empty_and_invalid_finding_are_not_evidence(self):
        for body in ("", "# heading\n", "app.py\t0\tfoo", "app.py\t1\t   "):
            with self.subTest(body=body):
                target = self.path / "empty.tsv"
                target.write_text(body, encoding="utf-8")
                with self.assertRaises(ValueError):
                    lane.read_findings(target)

    @unittest.skipUnless(os.name == "nt", "Windows prevents removing open files")
    def test_successful_close_releases_the_log(self):
        project = self.path / "root"
        project.mkdir()
        folder = self.path / "lane"
        marker = folder / "index/LIVE.json"
        marker.parent.mkdir(parents=True)
        marker.write_text(json.dumps({"root": str(project)}), encoding="utf-8")
        release = self.path / "release"
        # The stand-in holds the log until it is released, then for 0.2 s more: a wait that returns at once is seen.
        script = "import os, sys, time\nwhile not os.path.exists(sys.argv[1]):\n    time.sleep(0.02)\ntime.sleep(0.2)"
        with (folder / "holder.log").open("a") as log:
            proc = subprocess.Popen([sys.executable, "-I", "-B", "-c", script, str(release)], stdout=log, stderr=log)
        real = lane.wait_for_keeper

        def waited(*args, **kw):                        # released only once close waits: it ends because close waited
            release.touch()
            return real(*args, **kw)
        try:
            lane.write_lane(folder, {"root": str(project), "state": "open", "opened": "now", "held": True,
                                     "holder_pid": proc.pid})
            def answer(_folder, endpoint, data):
                if endpoint == "/stop":
                    marker.unlink()
                    return {"stopping": True}
                return {}
            empty = {"added": [], "changed": [], "deleted": [],
                     "counts": {"added": 0, "changed": 0, "deleted": 0}}
            with patch.object(lane, "ask_holder", side_effect=answer), patch.object(lane, "changes", return_value=empty), \
                    patch.object(lane, "wait_for_keeper", waited):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(lane.main(["close", str(folder)]), 0)
            self.assertIsNotNone(proc.poll())
            (folder / "holder.log").unlink()
        finally:
            release.touch()
            proc.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
