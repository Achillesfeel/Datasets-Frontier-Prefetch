"""Checked faults C530 to C536 in lane.py: compare's row reader, the verdict line, and close's page and holder test.
Each test failed before its fix. Offline, with stand-ins: no holder, no model. C534 is a model of a mapped drive:
same_folder is told that two spellings name one folder, as Windows would say of a subst or mapped drive."""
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


def run(*argv):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        code = lane.main([str(a) for a in argv])
    return code, json.loads(out.getvalue())


def reached():
    print("PROOF_REACHED", flush=True)                # the run got as far as the assertion that proves the fault


class Base(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name)
        self.root, self.lane, self.no_model = self.base / "root", self.base / "lane", self.base / "no model"
        self.root.mkdir()
        self.no_model.mkdir()
        (self.root / "a.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
        self.note, self.page = self.lane / "index" / "LIVE.json", self.lane / "CLOSE.md"

    def open(self):
        code, out = run("open", self.root, self.lane, "--model", self.no_model)
        self.assertEqual(code, 0, out)

    def held(self, keeper, note):
        """An open lane that says a holder with this process id holds it, with this object in LIVE.json."""
        self.open()
        self.note.parent.mkdir(exist_ok=True)
        self.note.write_text(json.dumps(note), encoding="utf-8")
        info = json.loads((self.lane / "LANE.json").read_text(encoding="utf-8"))
        lane.write_lane(self.lane, info | {"held": True, "holder_pid": keeper})

    def state(self):
        return json.loads((self.lane / "LANE.json").read_text(encoding="utf-8"))["state"]

    def rows(self, name, data):
        p = self.base / name
        p.write_bytes(data)
        return p


class Compare(Base):
    def test_c530_a_lone_cr_in_a_quote_does_not_cut_the_row_in_two(self):
        a = self.rows("a.tsv", b"src/a.py\t3\tfirst half\rsecond half\n")
        b = self.rows("b.tsv", b"src/a.py\t3\tfirst half second half\n")
        code, out = run("compare", a, b)
        reached()
        self.assertEqual(code, lane.EXIT_OK, out)
        self.assertTrue(out["agree_all"])

    def test_c530_crlf_rows_still_read_as_before(self):
        a = self.rows("a.tsv", b"src/a.py\t3\twords here\r\nsrc/b.py\t4\tmore\r\n")
        b = self.rows("b.tsv", b"src/a.py\t3\twords here\nsrc/b.py\t4\tmore\n")
        code, out = run("compare", a, b)
        self.assertEqual(code, lane.EXIT_OK, out)
        self.assertEqual(out["counts"]["agree"], 2)

    def test_c531_a_bad_row_is_named_with_its_file(self):
        good = self.rows("good.tsv", b"src/a.py\t3\tsome words\n")
        for row in ("src/a.py\t0\tsome words", "\t3\tsome words", "src/a.py\t3\t\"\"", "src/a.py\tthree\tsome words"):
            with self.subTest(row=row):
                bad = self.rows("bad.tsv", b"src/a.py\t3\tsome words\n" + row.encode() + b"\n")
                code, out = run("compare", good, bad)
                reached()
                self.assertEqual(code, lane.EXIT_USAGE)
                self.assertIn(str(bad), out["error"])
                self.assertIn(repr(row), out["error"])
                self.assertNotIn(str(good), out["error"])


class Verdicts(Base):
    def test_c532_a_long_first_line_is_not_read_whole(self):
        self.open()
        (self.root / "VERIFY-REPORT.md").write_bytes(b"\n  \nPASS " + b"x" * 1_000_000)
        with patch.object(lane, "LINE_MAX", 4096):    # the real limit is too large to write a file for
            code, out = run("close", self.lane)
        self.assertEqual(code, 0, out)
        first = out["verdicts"][0]["first_line"]
        reached()
        self.assertLessEqual(len(first), 4096)        # not the million characters of the line
        self.assertTrue(first.startswith("PASS xxx"))

    def test_c532_the_first_line_with_words_is_still_the_verdict(self):
        (self.root / "VERIFY-REPORT.md").write_bytes(b"\xef\xbb\xbf\r\n \r\n  FAIL: two not confirmed  \r\nmore\r\n")
        (self.root / "sub").mkdir()
        (self.root / "sub" / "VERIFY-REPORT.md").write_text("PASS\nmore\n", encoding="utf-16")
        (self.root / "empty").mkdir()
        (self.root / "empty" / "VERIFY-REPORT.md").write_bytes(b"\n\n   \n")
        got = lane.verdicts(self.root, ["VERIFY-REPORT.md", "sub/VERIFY-REPORT.md", "empty/VERIFY-REPORT.md", "a.py"])
        self.assertEqual(got, [("VERIFY-REPORT.md", "FAIL: two not confirmed"), ("sub/VERIFY-REPORT.md", "PASS"),
                               ("empty/VERIFY-REPORT.md", "(empty)")])


class Close(Base):
    def test_c534_the_lanes_own_holder_under_another_spelling_is_not_foreign(self):
        alias = str(self.base / "mapped drive" / "root")      # not there: resolve() cannot make it the root
        self.held(None, {"root": alias})
        self.note.unlink()                            # the holder has gone; only the test of whose it was is left
        real = lane.same_folder
        one = {os.path.normcase(alias), os.path.normcase(str(self.root.resolve()))}

        def same(a, b):
            return {os.path.normcase(str(a)), os.path.normcase(str(b))} == one or real(a, b)

        with patch.object(lane, "read_live", return_value={"root": alias}), patch.object(lane, "same_folder", same):
            code, out = run("close", self.lane)
        reached()
        self.assertEqual(code, lane.EXIT_OK, out)
        self.assertEqual(self.state(), "closed")

    def test_c534_a_holder_of_another_folder_is_still_foreign(self):
        self.held(None, {"root": str(self.base)})
        code, out = run("close", self.lane)
        self.assertEqual(code, lane.EXIT_STATE)
        self.assertIn("foreign holder", out["error"])
        self.assertEqual(self.state(), "open")

    def test_c535_no_closing_page_while_the_holder_still_runs(self):
        proc = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.held(proc.pid, {"root": str(self.root), "pid": proc.pid})
        for page, before in ((self.page, None), (self.base / "mine.md", "the page of an earlier close\n")):
            with self.subTest(page=page.name):
                if before is not None:
                    page.write_text(before, encoding="utf-8")
                with patch.object(lane, "ask_holder", return_value=None), patch.object(lane, "STOP_WAIT", 0.2), \
                        patch.object(lane, "wait_for_keeper", return_value=False):
                    code, out = run("close", self.lane, "--page", page)
                self.assertEqual(code, lane.EXIT_FAILED)
                self.assertIn("lane remains open", out["error"])
                self.assertEqual(self.state(), "open")
                reached()
                self.assertEqual(page.read_text(encoding="utf-8") if page.exists() else None, before)
                self.assertEqual([p.name for p in page.parent.iterdir() if p.name.startswith(page.name + ".")], [])

    def test_c535_the_page_is_there_once_the_lane_is_closed(self):
        self.open()
        code, out = run("close", self.lane)
        self.assertEqual(code, 0, out)
        self.assertTrue(self.page.read_text(encoding="utf-8").startswith("# Lane closed"))
        self.assertEqual([p.name for p in self.lane.iterdir() if p.name.startswith("CLOSE.md.")], [])

    def test_c535_a_page_that_is_a_folder_is_refused_before_the_holder_is_asked(self):
        self.held(None, {"root": str(self.root)})
        with patch.object(lane, "ask_holder", return_value=None) as ask:
            code, out = run("close", self.lane, "--page", self.base)
        self.assertEqual(code, lane.EXIT_FAILED)
        self.assertIn("closing page", out["error"])
        self.assertEqual(ask.call_count, 0)

    def test_c536_a_name_utf8_cannot_hold_does_not_stop_the_close(self):
        self.open()
        name = "bad\udc80name.txt"                    # NTFS keeps an unpaired surrogate; Linux gives one for a stray byte
        try:
            (self.root / name).write_bytes(b"x")
        except (OSError, ValueError) as exc:
            self.skipTest(f"this disk does not take such a name: {exc}")
        reached()
        code, out = run("close", self.lane)           # before the fix: UnicodeEncodeError, and an empty page
        self.assertEqual(code, 0, out)
        self.assertEqual(self.state(), "closed")
        self.assertIn("- bad\\udc80name.txt", self.page.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
