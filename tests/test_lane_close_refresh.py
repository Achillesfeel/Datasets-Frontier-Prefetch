"""P1-5: close does not ask the holder for a refresh it would throw away; changed still does."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

scripts = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
sys.path.insert(0, str(scripts))
spec = importlib.util.spec_from_file_location("lane_close_refresh", scripts / "lane.py")
lane = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lane)


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = lane.main([str(a) for a in argv])
    return code, json.loads(out.getvalue())


class CloseRefreshTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root, self.lane, no_model = base / "root", base / "lane", base / "no model"
        (self.root / "src").mkdir(parents=True)
        (self.root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
        no_model.mkdir()
        code, _ = run("open", self.root, self.lane, "--model", no_model)
        self.assertEqual(code, 0)
        self.asked = []
        self.patch = mock.patch.object(lane, "ask_holder", lambda ln, path, payload: self.asked.append(path))
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_close_does_not_ask_for_a_refresh(self):
        code, out = run("close", self.lane)
        self.assertEqual(code, 0, out)
        self.assertNotIn("/refresh", self.asked)

    def test_changed_still_asks_for_a_refresh(self):
        code, out = run("changed", self.lane)
        self.assertEqual(code, 0, out)
        self.assertIn("/refresh", self.asked)
        self.assertIn("holder_refresh", out)


if __name__ == "__main__":
    unittest.main()
