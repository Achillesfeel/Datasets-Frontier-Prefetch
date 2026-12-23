"""Review items C692 and C696: cases the older tests could not reach. Offline: no gh and no network."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import re
import tempfile
import threading
import unittest
from unittest.mock import patch

scripts = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"


def load(name):
    spec = importlib.util.spec_from_file_location("review67_" + name, scripts / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


packet, batch = load("packet"), load("prefetch")
CHUNK = 65536  # what run_capped asks for in one read


class DriveLetter(unittest.TestCase):
    def test_a_literal_drive_path_is_refused_whole_on_every_system(self):
        # Written out, not taken from this PC's temporary folder: that has no drive letter on Linux or macOS.
        with tempfile.TemporaryDirectory() as tmp:
            root, brief = Path(tmp, "root"), Path(tmp, "BLOCK.md")
            root.mkdir()
            (root / "ok.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
            (root / "job.py").write_text("NOT NAMED BY THE BRIEF\n", encoding="utf-8")
            brief.write_text("ok.py and C:\\outside\\job.py:12\n", encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = packet.main(["--root", str(root), "--brief", str(brief)])
            body = Path(tmp, "PREFETCH.md").read_text(encoding="utf-8")
        self.assertEqual((code, json.loads(out.getvalue())[0]["files"]), (0, ["ok.py"]))
        self.assertNotIn("NOT NAMED", body)  # C: read as a file plus a line would leave job.py to be found by name
        skipped = re.search(r"(?ms)^## Not included\n(.*?)(?=^## |\Z)", body)
        self.assertIsNotNone(skipped, body)
        self.assertIn("`C:\\outside\\job.py:12`: absolute path", skipped.group(1))
        self.assertEqual(skipped.group(1).count("\n- "), 0, skipped.group(1))  # one entry, not one for each piece


class FakeGh:
    """Stands in for the gh process under run_capped: `chunks` reads of CHUNK bytes, then the end of the output."""

    def __init__(self, chunks, first=b""):
        self.left, self.first, self.reads, self.killed = chunks, first, 0, False
        self.ended = threading.Event()
        self.stdout, self.stderr, self.returncode = self, io.BytesIO(), None

    def read1(self, size):
        if self.killed or not self.left:
            self.exit(0)
            return b""
        self.left -= 1
        self.reads += 1
        data, self.first = self.first or b"x" * size, b""
        return data

    def close(self):
        pass

    def exit(self, code):
        if self.returncode is None:
            self.returncode = code
        self.ended.set()

    def kill(self):
        self.killed = True
        self.exit(1)

    def wait(self, timeout=None):
        if not self.ended.wait(10):  # never reached while the reader ends the output or stops gh
            raise AssertionError("the fake gh was neither read to its end nor stopped")
        return self.returncode


class CappedRead(unittest.TestCase):
    """--paginate with --max-bytes goes through the real run_capped; only the process under it is faked."""

    def read(self, gh, *args):
        out = io.StringIO()
        with patch.object(batch, "find_gh", return_value="gh"), patch.object(batch.subprocess, "Popen", return_value=gh) as popen, \
                patch.object(batch.subprocess, "run", side_effect=AssertionError("the capped read was not used")), \
                contextlib.redirect_stdout(out):
            code = batch.main(["--paginate", *args, "repos/a/b/issues"])
        self.assertEqual(popen.call_args[0][0], ["gh", "api", "--method", "GET", "--paginate", "--", "repos/a/b/issues"])
        return code, json.loads(out.getvalue())[0]

    def test_gh_is_stopped_at_the_cap_and_the_row_says_the_size_is_a_lower_bound(self):
        gh = FakeGh(chunks=40)  # 2.6 MB of pages if nothing stops it
        code, row = self.read(gh, "--max-bytes", "100000")
        self.assertEqual((gh.reads, gh.killed), (2, True))  # the second read passes 100000 and is the last
        self.assertEqual((code, row["ok"], row["exit"], row["data"], row.get("bytes")), (1, False, 1, None, 2 * CHUNK))
        self.assertIn(f"at least {2 * CHUNK} bytes exceeds --max-bytes 100000", row["error"])
        self.assertIn("lower bound", row["error"])

    def test_a_reply_under_the_cap_is_read_to_its_end_and_is_not_called_cut(self):
        gh = FakeGh(chunks=1, first=b"[1]\n[2]")
        code, row = self.read(gh, "--max-bytes", "100000")
        self.assertEqual((code, row, gh.killed), (0, {"path": "repos/a/b/issues", "ok": True, "exit": 0, "data": [1, 2]}, False))

    def test_a_reply_of_exactly_the_cap_is_kept(self):
        gh = FakeGh(chunks=1, first=b"[" + b"1," * 49 + b"1]")  # 101 bytes
        code, row = self.read(gh, "--max-bytes", "101")
        self.assertEqual((code, row["ok"], row["data"], gh.killed), (0, True, [1] * 50, False))


if __name__ == "__main__":
    unittest.main()
