"""Review items C380 to C383 for benchmarks/questions.py. Every child process is replaced, so nothing real starts."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "benchmark_questions", Path(__file__).resolve().parents[1] / "benchmarks/questions.py")
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)

REL = "skills/prefetch/scripts/prefetch.py"


class Children:
    """Stands in for command(): answers as the scripts would and keeps the calls it got."""

    def __init__(self, open_fails=False, close_fails=False, groups=3):
        self.open_fails, self.close_fails, self.groups, self.calls = open_fails, close_fails, groups, []

    def __call__(self, script, *args, **options):
        step = args[0] if script == "lane.py" else script
        self.calls.append(step)
        if step == "open":
            if self.open_fails:                    # the holder was already spawned when lane.py gave up
                raise subprocess.CalledProcessError(7, "lane.py open")
            return {"held": True}
        if step == "close":
            if self.close_fails:
                raise subprocess.CalledProcessError(7, "lane.py close")
            return {"holder_stopped": True}
        if step == "meaning_packet.py":
            method = "keywords" if "--keywords-only" in args else "keywords+meaning"
            return [{"ok": True, "method": method, "ran_on": "cpu"} for _ in bench.CASES]
        return {"packets": self.groups}


class Benchmark(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def run_main(self, children, *extra):
        out = io.StringIO()
        with mock.patch.object(bench, "command", children), mock.patch.object(bench, "score", lambda *a: 0), \
                mock.patch.object(sys, "argv", ["questions.py", str(self.root), *extra]), \
                contextlib.redirect_stdout(out):
            try:
                bench.main()
            finally:
                self.printed = out.getvalue()

    def test_c380_a_break_only_splitlines_knows_does_not_shift_the_reference_line(self):
        for name, odd in [("form feed", "\f"), ("vertical tab", "\v"), ("lone CR", "\r"),
                          ("U+0085", "\x85"), ("U+2028", "\u2028")]:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root, packets = Path(tmp) / "src", Path(tmp) / "packets"
                (root / REL).parent.mkdir(parents=True)
                packets.mkdir()
                first, target = f"a = 1{odd}b = 2", "    delay = min(int(found), 60)"
                (root / REL).write_bytes(f"{first}\n{target}\n".encode("utf-8"))
                # As the packet tools number it: split at LF only, so the reference is line 2.
                (packets / "q00.md").write_bytes(
                    f"marker\n\n### {REL} lines 1-2\n    1  {first}\n    2  {target}\n".encode("utf-8"))
                with mock.patch.object(bench, "CASES", [("q", "prefetch.py", "delay = min(int(found")]):
                    self.assertEqual(bench.score(packets, root), 1)

    def test_c380_a_crlf_source_still_scores(self):
        root, packets = self.root / "src", self.root / "packets"
        (root / REL).parent.mkdir(parents=True)
        packets.mkdir()
        (root / REL).write_bytes(b"a = 1\r\n    delay = min(int(found), 60)\r\n")
        (packets / "q00.md").write_bytes(
            f"marker\n\n### {REL} lines 1-2\n    1  a = 1\n    2      delay = min(int(found), 60)\n".encode("utf-8"))
        with mock.patch.object(bench, "CASES", [("q", "prefetch.py", "delay = min(int(found")]):
            self.assertEqual(bench.score(packets, root), 1)

    def test_c380_a_crlf_packet_still_scores(self):
        # A packet written in text mode on Windows: every line ends CR LF.
        root, packets = self.root / "src", self.root / "packets"
        (root / REL).parent.mkdir(parents=True)
        packets.mkdir()
        (root / REL).write_bytes(b"a = 1\n    delay = min(int(found), 60)\n")
        (packets / "q00.md").write_bytes(
            f"marker\n\n### {REL} lines 1-2\n    1  a = 1\n    2      delay = min(int(found), 60)\n"
            .replace("\n", "\r\n").encode("utf-8"))
        with mock.patch.object(bench, "CASES", [("q", "prefetch.py", "delay = min(int(found")]):
            self.assertEqual(bench.score(packets, root), 1)

    def test_c381_a_failed_open_still_closes_the_lane(self):
        children = Children(open_fails=True)
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            self.run_main(children, "--model", str(self.root))
        self.assertEqual(caught.exception.cmd, "lane.py open")
        self.assertEqual(children.calls, ["open", "close"])

    def test_c381_a_close_that_finds_no_lane_does_not_hide_the_open_error(self):
        children = Children(open_fails=True, close_fails=True)
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            self.run_main(children, "--model", str(self.root))
        self.assertEqual(caught.exception.cmd, "lane.py open")

    def test_c383_a_close_that_fails_after_another_error_is_still_reported(self):
        # The result is never printed on this path, so the close error must reach stderr.
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaisesRegex(RuntimeError, "Unexpected number of groups"):
            self.run_main(Children(close_fails=True, groups=4), "--model", str(self.root))
        self.assertIn("lane.py close", err.getvalue())

    def test_c382_the_group_count_follows_the_number_of_cases(self):
        thirteen = bench.CASES + [("One more question?", "lane.py", "x")]
        with mock.patch.object(bench, "CASES", thirteen):
            self.run_main(Children(groups=4))
        self.assertEqual(json.loads(self.printed)["reader_packets"], 4)

    def test_c382_a_wrong_group_count_is_still_refused(self):
        with self.assertRaisesRegex(RuntimeError, "Unexpected number of groups"):
            self.run_main(Children(groups=4))

    def test_c383_a_failed_close_keeps_the_measurements(self):
        children = Children(close_fails=True)
        with self.assertRaises(SystemExit) as caught:    # still a failure: the holder may be running
            self.run_main(children, "--model", str(self.root))
        self.assertEqual(caught.exception.code, 1)
        result = json.loads(self.printed)
        self.assertEqual(len(result["keyword"]["seconds"]), 3)
        self.assertIs(result["stopped"], False)
        self.assertIn("lane.py close", result["close_error"])


if __name__ == "__main__":
    unittest.main()
