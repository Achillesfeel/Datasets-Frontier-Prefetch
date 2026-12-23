"""Regression tests for the 2026-11-28 fixes: one test per known issue (see SKILL.md)."""
import contextlib, importlib.util, io, json, subprocess, tempfile, threading
from pathlib import Path
import unittest
from unittest.mock import patch

script = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts/prefetch.py"
spec = importlib.util.spec_from_file_location("ghb", script)
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)


def cli(b, args, reply):
    out, err = io.StringIO(), io.StringIO()
    with patch.object(b, "find_gh", return_value="gh"), patch.object(b.subprocess, "run", side_effect=reply), \
         patch.object(b, "run_capped", lambda cmd, timeout, cap: (b.subprocess.run(cmd, timeout=timeout), False)), \
         patch("time.sleep", lambda s: None), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try: code = b.main(args)
        except SystemExit as e: code = e.code
    return code, out.getvalue(), err.getvalue()

def rows(text):
    text = text.strip()
    try: return json.loads(text)
    except ValueError: return [json.loads(l) for l in text.splitlines() if l.strip()]

def cp(cmd, rc, out=b"", err=b""): return subprocess.CompletedProcess(cmd, rc, out, err)


class FixTests(unittest.TestCase):
    def test_p01_rate_limit_is_retried_and_404_is_not(self):
        n = {"c": 0}
        def r(cmd, **k):
            n["c"] += 1
            return cp(cmd, 1, b"", b"HTTP 429: API rate limit exceeded") if n["c"] < 3 else cp(cmd, 0, b'{"ok":1}')
        code, out, _ = cli(batch, ["user"], r)
        self.assertEqual((code, rows(out)[0]["data"], n["c"]), (0, {"ok": 1}, 3))
        m = {"c": 0}
        def r2(cmd, **k):
            m["c"] += 1
            return cp(cmd, 1, b"", b"HTTP 404: Not Found")
        code2, _, _ = cli(batch, ["user"], r2)
        self.assertEqual((code2, m["c"]), (1, 1))

    def test_p02_p03_endpoints_encoded_or_graphql_in_any_case_are_refused(self):
        for v in ("repos/a/b/%2e%2e/c", "g%72aphql", "repos/a/%252e%252e/x", "GraphQL", "GRAPHQL/", "graphql?x=1", "/Graphql"):
            with self.subTest(endpoint=v), self.assertRaises(ValueError):
                batch.endpoint(v)
        for v in ("repos/a/b/issues?labels=a%2Cb", "repos/a/graphql-tools"):
            with self.subTest(endpoint=v):
                self.assertEqual(batch.endpoint(v), v)

    def test_p04_signal_exit_code(self):
        code, out, _ = cli(batch, ["user"], lambda cmd, **k: cp(cmd, -9, b"", b""))
        r = rows(out)[0]
        self.assertEqual((r["exit"], r["ok"]), (137, False))
        self.assertTrue("9" in str(r.get("error", "")) or "KILL" in str(r.get("error", "")).upper())

    def test_p05_intermixed_arguments(self):
        code, out, _ = cli(batch, ["user", "--jobs", "2", "repos/a/b"], lambda cmd, **k: cp(cmd, 0, b"1"))
        self.assertEqual((code, [x["path"] for x in rows(out)]), (0, ["user", "repos/a/b"]))

    def test_p06_utf16_list_file_and_undecodable_list_file(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "l.txt")
            f.write_bytes("user\r\nrepos/a/b\r\n".encode("utf-16"))
            code, out, err = cli(batch, ["--list-file", str(f)], lambda cmd, **k: cp(cmd, 0, b"1"))
            self.assertEqual((code, len(rows(out))), (0, 2))
            g = Path(d, "g.txt")
            g.write_bytes(b"\xff\xfe\x00\xd8\x00")  # utf-16 BOM + lone surrogate
            code2, _, err2 = cli(batch, ["--list-file", str(g)], lambda cmd, **k: cp(cmd, 0, b"1"))
            self.assertEqual(code2, 2)
            self.assertIn("g.txt", err2)

    def test_p07_invalid_utf8_output_stays_ok(self):
        code, out, _ = cli(batch, ["--jq", ".name", "user"], lambda cmd, **k: cp(cmd, 0, b"caf\xff\n"))
        self.assertEqual((code, rows(out)[0]["ok"]), (0, True))
        code2, out2, _ = cli(batch, ["user"], lambda cmd, **k: cp(cmd, 0, b'{"n":"caf\xff"}'))
        self.assertEqual((code2, rows(out2)[0]["ok"]), (0, True))
        self.assertTrue(rows(out2)[0]["data"]["n"].startswith("caf"))

    def test_p08_max_bytes_cap(self):
        big = json.dumps({"x": "a" * 100}).encode()
        code, out, _ = cli(batch, ["--max-bytes", "10", "user"], lambda cmd, **k: cp(cmd, 0, big))
        r = rows(out)[0]
        self.assertEqual((code, r["ok"], r.get("bytes"), r["data"]), (1, False, len(big), None))
        huge = json.dumps({"x": "a" * 2_000_000}).encode()
        self.assertEqual(cli(batch, ["user"], lambda cmd, **k: cp(cmd, 0, huge))[0], 1)
        self.assertEqual(cli(batch, ["--max-bytes", "0", "user"], lambda cmd, **k: cp(cmd, 0, huge))[0], 0)

    def test_p09_empty_and_html_output(self):
        code, out, _ = cli(batch, ["user"], lambda cmd, **k: cp(cmd, 0, b""))
        r = rows(out)[0]
        self.assertEqual((r["ok"], r["data"]), (True, None))
        # Without --jq: gh applies --jq to JSON only, so a proxy page can never come back as filtered output.
        code2, out2, _ = cli(batch, ["user"], lambda cmd, **k: cp(cmd, 0, b"<!DOCTYPE html><html><body>proxy</body></html>"))
        self.assertEqual((code2, rows(out2)[0]["ok"]), (1, False))
        code3, out3, _ = cli(batch, ["user"], lambda cmd, **k: cp(cmd, 0, b"  <html>x</html>"))
        self.assertEqual((code3, rows(out3)[0]["ok"]), (1, False))

    def test_p10_deadline_cuts_a_hung_call(self):
        done = threading.Event()
        def r(cmd, **k):
            if cmd[-1] == "slow":
                done.wait(5)  # hangs until main has returned; a main that waits for it gets an ok row, not 124
            return cp(cmd, 0, b"1")
        out, err = io.StringIO(), io.StringIO()
        with patch.object(batch, "find_gh", return_value="gh"), patch.object(batch.subprocess, "run", side_effect=r), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                batch.main(["--deadline", "1", "fast", "slow"])
            except SystemExit:
                pass
            finally:
                done.set()  # no worker is left waiting
        byp = {x["path"]: x for x in rows(out.getvalue())}
        self.assertEqual(byp["slow"]["exit"], 124)
        self.assertTrue(byp["fast"]["ok"])

    def test_p10_jsonl_is_one_line_per_row_with_index(self):
        _, out2, _ = cli(batch, ["--jsonl", "a", "b"], lambda cmd, **k: cp(cmd, 0, b"1"))
        lines = [json.loads(line) for line in out2.strip().splitlines()]
        self.assertEqual(sorted(x.get("index") for x in lines), [0, 1])

    def test_p11_paginate_is_passed_to_gh(self):
        seen = []
        def r(cmd, **k):
            seen.append(cmd)
            return cp(cmd, 0, b"[1]")
        code, _, _ = cli(batch, ["--paginate", "repos/a/b/issues"], r)
        self.assertEqual(code, 0)
        self.assertIn("--paginate", seen[0])

    def test_paginated_object_pages_are_a_list_whatever_the_page_count(self):
        def data(body, *flags):
            code, out, _ = cli(batch, [*flags, "repos/a/b/actions/runs"], lambda cmd, **k: cp(cmd, 0, body))
            self.assertEqual(code, 0)
            return rows(out)[0]["data"]
        one, two = {"total_count": 2, "workflow_runs": [1]}, {"total_count": 2, "workflow_runs": [2]}
        first, second = json.dumps(one).encode(), json.dumps(two).encode()
        self.assertEqual(data(first + second, "--paginate"), [one, two])
        self.assertEqual(data(first, "--paginate"), [one])
        self.assertEqual(data(first), one)  # without --paginate the reply is unchanged
        self.assertEqual(data(b"[1]", "--paginate"), [1])  # array pages still merge
        self.assertEqual(data(b"[]", "--paginate"), [])

    def test_default_deadline_ends_before_a_120_second_tool_timeout(self):
        seen = []
        def r(cmd, **k):
            seen.append(k["timeout"])
            return cp(cmd, 0, b"1")
        with patch.object(batch, "CALL_TIMEOUT", 1000):
            code, _, _ = cli(batch, ["user"], r)
        self.assertEqual(code, 0)
        self.assertLess(seen[0], 120)

    def test_paginated_call_is_bound_by_the_deadline_not_the_per_call_cap(self):
        def r(cmd, **k):  # a paginated read that needs 100 seconds
            if k["timeout"] < 100:
                raise subprocess.TimeoutExpired(cmd, k["timeout"])
            return cp(cmd, 0, b"[1]\n[2]")
        code, out, _ = cli(batch, ["--paginate", "--deadline", "200", "repos/a/b/issues"], r)
        self.assertEqual((code, rows(out)[0]["data"]), (0, [1, 2]))
        code, out, _ = cli(batch, ["--paginate", "--deadline", "50", "repos/a/b/issues"], r)
        self.assertEqual((code, rows(out)[0]["exit"], rows(out)[0]["error"]), (1, 124, batch.DEADLINE_ERROR))
        code, out, _ = cli(batch, ["--deadline", "200", "repos/a/b/issues"], r)
        self.assertIn("90 seconds", rows(out)[0]["error"])


class LaunchFixTests(unittest.TestCase):
    """Found by the skill-creator live test before launch."""

    def test_list_file_can_give_each_endpoint_its_own_filter(self):
        d = tempfile.mkdtemp(); f = Path(d, "l.txt")
        f.write_text("repos/a/b/commits/x\t.commit.message\nrepos/a/b/pulls/1\t.state\nrepos/a/b\n", encoding="utf-8")
        seen = {}
        def r(cmd, **k):
            seen[cmd[-1]] = cmd[cmd.index("--jq") + 1] if "--jq" in cmd else None
            return cp(cmd, 0, b'"v"\n' if "--jq" in cmd else b'{"x":1}')
        code, out, err = cli(batch, ["--list-file", str(f)], r)
        self.assertEqual(code, 0, err)
        self.assertEqual(seen, {"repos/a/b/commits/x": ".commit.message", "repos/a/b/pulls/1": ".state", "repos/a/b": None})
        self.assertEqual(rows(out)[2]["data"], {"x": 1})

    def test_command_line_jq_is_the_default_for_list_lines_without_one(self):
        d = tempfile.mkdtemp(); f = Path(d, "l.txt"); f.write_text("a\nb\t.y\n", encoding="utf-8")
        seen = {}
        def r(cmd, **k):
            seen[cmd[-1]] = cmd[cmd.index("--jq") + 1]
            return cp(cmd, 0, b"v\n")
        code, out, err = cli(batch, ["--jq", ".x", "--list-file", str(f)], r)
        self.assertEqual((code, seen), (0, {"a": ".x", "b": ".y"}))

    def test_empty_filter_output_is_flagged(self):
        code, out, _ = cli(batch, ["--jq", ".commit.message", "repos/a/b/pulls/1"], lambda cmd, **k: cp(cmd, 0, b"\n"))
        r = rows(out)[0]
        self.assertTrue(r["ok"])
        self.assertIn("filter may not fit", r.get("note", ""))

    def test_first_line_with_paginate_is_refused(self):
        code, out, err = cli(batch, ["--jq", ".title", "--first-line", "--paginate", "repos/a/b/issues"],
                             lambda cmd, **k: cp(cmd, 0, b"t\n"))
        self.assertEqual(code, 2)
        self.assertIn("--first-line cannot be combined with --paginate", err)  # the usage line names every option

    def test_first_line_needs_a_filter_for_every_endpoint(self):
        d = tempfile.mkdtemp(); f = Path(d, "l.txt"); f.write_text("a\t.x\nb\n", encoding="utf-8")
        code, out, err = cli(batch, ["--first-line", "--list-file", str(f)], lambda cmd, **k: cp(cmd, 0, b"v\n"))
        self.assertEqual(code, 2)
        self.assertIn("every endpoint", err)


if __name__ == "__main__":
    unittest.main()
