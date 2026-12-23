import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch


script = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts/prefetch.py"
spec = importlib.util.spec_from_file_location("prefetch", script)
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)


class BatchTests(unittest.TestCase):
    def test_first_line_uses_plain_selector_and_preserves_blank_subject(self):
        for raw, expected in [(b"subject\r\n\r\nbody\r\n", "subject"), (b"\nbody\n", ""), (b"single", "single")]:
            def reply(cmd, **kwargs):
                self.assertEqual(cmd[5], ".commit.message")
                return subprocess.CompletedProcess(cmd, 0, raw, b"")
            code, rows = self.cli(["--jq", ".commit.message", "--first-line", "repos/org/project/commits/main"], reply)
            self.assertEqual((code, rows[0]["data"]), (0, expected))

    def cli(self, args, response):
        stream = io.StringIO()
        with patch.object(batch, "find_gh", return_value="gh"), patch.object(batch.subprocess, "run", side_effect=response), contextlib.redirect_stdout(stream):
            result = batch.main(args)
        return result, json.loads(stream.getvalue())

    def test_single_result_preserves_json_types(self):
        for value in [[], [1], [1, 2], {}, {"a": None}, 0, False, None, "text"]:
            with self.subTest(value=value):
                def reply(cmd, **kwargs):
                    self.assertEqual(cmd, ["gh", "api", "--method", "GET", "--", "user"])
                    self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
                    return subprocess.CompletedProcess(cmd, 0, json.dumps(value).encode(), b"")
                result, rows = self.cli(["user"], reply)
                self.assertEqual(result, 0)
                self.assertEqual(rows, [{"path": "user", "ok": True, "exit": 0, "data": value}])

    def test_projected_text_query_commas_duplicate_order_and_overlap(self):
        gate, lock, later = threading.Barrier(3), threading.Lock(), threading.Event()
        vals = ["repos/org/b/issues?labels=a,b", "user", "user"]
        seen = []
        def reply(cmd, **kwargs):
            self.assertEqual(cmd[:6], ["gh", "api", "--method", "GET", "--jq", ".name"])
            self.assertEqual(cmd[-2], "--")
            gate.wait(timeout=3)
            with lock:
                seen.append(cmd[-1])
                both = seen.count("user") == 2
            if cmd[-1] != "user":  # the first input answers last, so completion order is never input order
                self.assertTrue(later.wait(timeout=3))
                time.sleep(0.2)  # lets the two rows before it be collected
            elif both:
                later.set()
            return subprocess.CompletedProcess(cmd, 0, (cmd[-1] + "\n").encode(), b"")
        result, rows = self.cli(["--jq", ".name", "--jobs", "3", *vals], reply)
        self.assertEqual(result, 0)
        self.assertEqual([r["path"] for r in rows], vals)
        self.assertEqual(sorted(seen), sorted(vals))  # the repeated path is read twice
        self.assertEqual([r["data"] for r in rows], vals)

    def test_invalid_path_is_rejected_before_entire_batch(self):
        for item in ["-f", "--method", "https://example.com/demo", "//external/api", "user a", "../user", "graphql", "a\\b", "a#b",
                     "repos/{owner}/{repo}/pulls/12", "repos/o/{repo}", "search/issues?q=repo:{owner}/{repo}"]:
            # gh is "found", so exit 2 can only come from the endpoint check and not from a PC without gh
            with self.subTest(path=item), patch.object(batch, "find_gh", return_value="gh"), patch.object(batch.subprocess, "run") as run, contextlib.redirect_stderr(io.StringIO()) as said, self.assertRaises(SystemExit) as err:
                try:
                    batch.main(["--", "user", item])
                finally:
                    run.assert_not_called()
            self.assertEqual(err.exception.code, 2)
            self.assertRegex(said.getvalue(), r"error: (Supply a relative REST endpoint|Each REST endpoint must be a single path|Write the full OWNER/REPO)")

    def test_list_file_is_literal_and_blank_lines_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Path(tmp) / "[paths].txt"
            paths.write_text("/user\n\nrate_limit\n", encoding="utf-8-sig")
            result, rows = self.cli(["--list-file", str(paths)], lambda cmd, **_: subprocess.CompletedProcess(cmd, 0, b"{}", b""))
        self.assertEqual(result, 0)
        self.assertEqual([r["path"] for r in rows], ["user", "rate_limit"])

    def test_partial_failure_continues_and_is_visible_at_process_exit(self):
        def reply(cmd, **kwargs):
            if cmd[-1] == "missing":
                return subprocess.CompletedProcess(cmd, 1, b'{"message":"missing"}', b"HTTP 404")
            return subprocess.CompletedProcess(cmd, 0, b'[{"id":1}]', b"")
        result, rows = self.cli(["missing", "user"], reply)
        self.assertEqual(result, 1)
        self.assertFalse(rows[0]["ok"])
        self.assertIn("404", rows[0]["error"])
        self.assertEqual(rows[1]["data"], [{"id": 1}])

    def test_invalid_json_timeout_and_launch_error_are_per_request(self):
        def reply(cmd, **kwargs):
            if cmd[-1] == "slow":
                raise subprocess.TimeoutExpired(cmd, 90)
            if cmd[-1] == "absent":
                raise FileNotFoundError("unavailable")
            return subprocess.CompletedProcess(cmd, 0, b"<html>", b"")
        result, rows = self.cli(["slow", "absent", "invalid"], reply)
        self.assertEqual(result, 1)
        self.assertEqual([r["exit"] for r in rows], [124, 1, 1])

    def test_cli_lookup_ignores_current_and_relative_folders(self):
        name = "gh.exe" if batch.os.name == "nt" else "gh"
        with tempfile.TemporaryDirectory() as here, tempfile.TemporaryDirectory() as real:
            planted, wanted = Path(here) / name, Path(real) / name
            for p in (planted, wanted):
                p.write_bytes(b"")
                p.chmod(0o755)
            old = Path.cwd()
            batch.os.chdir(here)
            try:
                sep = batch.os.pathsep
                self.assertIsNone(batch.find_gh({"PATH": ""}), "found a gh.exe in the current folder")
                self.assertIsNone(batch.find_gh({"PATH": "." + sep + "relative"}), "followed a relative PATH entry")
                self.assertEqual(batch.find_gh({"PATH": "." + sep + f'"{real}"'}), str(wanted))
            finally:
                batch.os.chdir(old)

    def test_list_file_trims_whitespace_only_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Path(tmp) / "paths.txt"
            paths.write_text("user  \n   \n\trate_limit\n", encoding="utf-8")
            result, rows = self.cli(["--list-file", str(paths)], lambda cmd, **_: subprocess.CompletedProcess(cmd, 0, b"{}", b""))
        self.assertEqual((result, [r["path"] for r in rows]), (0, ["user", "rate_limit"]))

    def test_offline_missing_cli_empty_list_and_width(self):
        # Only the first case has no gh: in the others exit 2 must come from the usage check itself.
        for args, gh, cause in [(["user"], None, "GitHub CLI (gh) is unavailable"), ([], "gh", "Name at least one REST endpoint"),
                                (["--jobs", "0", "user"], "gh", "argument --jobs: invalid choice"),
                                (["--jobs", "17", "user"], "gh", "argument --jobs: invalid choice")]:
            with self.subTest(args=args), patch.object(batch, "find_gh", return_value=gh), patch.object(batch.subprocess, "run") as run, contextlib.redirect_stderr(io.StringIO()) as said, self.assertRaises(SystemExit) as err:
                try:
                    batch.main(args)
                finally:
                    run.assert_not_called()
            self.assertEqual(err.exception.code, 2)
            self.assertIn(cause, said.getvalue())


if __name__ == "__main__":
    unittest.main()
