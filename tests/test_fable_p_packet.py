"""Faults found in review of packet.py: leaks, lost packets, hangs and repeated work."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
sys.path.insert(0, str(SCRIPTS))
import packet  # noqa: E402


class Lab(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.root = self.tmp / "root"
        self.make({"ok.py": "one\ntwo\nthree\n"})

    def make(self, files):
        for rel, text in files.items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8", newline="\n")

    def main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = packet.main([str(a) for a in args])
            except SystemExit as exc:
                return exc.code, [], err.getvalue()
        return code, json.loads(out.getvalue()), err.getvalue()

    def build(self, brief, *args):
        (self.tmp / "brief.md").write_text(brief, encoding="utf-8")
        code, rows, _ = self.main("--root", self.root, "--brief", self.tmp / "brief.md", *args)
        out = self.tmp / "PREFETCH.md"
        return code, rows[0], out.read_text(encoding="utf-8") if out.exists() else ""

    def batch(self, briefs, **extra):
        lines = []
        for i, text in enumerate(briefs):
            brief = self.tmp / f"b{i}.md"
            brief.write_text(text, encoding="utf-8")
            lines.append(json.dumps({"root": str(self.root), "brief": str(brief), "out": str(self.tmp / f"o{i}.md"),
                                     **extra}, ensure_ascii=False))
        (self.tmp / "list.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return self.main("--list-file", self.tmp / "list.jsonl")


class Quotes(unittest.TestCase):
    def test_a_piece_of_a_larger_number_is_not_the_quote(self):  # F201
        for quote, text in [("1,000", "costs 1,000,000"), ("000", "1,000"), ("3.", "3.5"), (".5", "1.5"),
                            ("costs 1", "costs 1,000")]:
            with self.subTest(quote=quote, text=text):
                self.assertFalse(packet.has_quote(quote, text))

    def test_whole_numbers_and_parts_of_a_list_still_match(self):
        for quote, text in [("1,000", "costs 1,000, or so"), ("1,000", "costs 1,000."), ("3.", "it costs 3."),
                            (".5", "x = .5"), ("f(1", "f(1,2)"), ("2)", "f(1,2)"), ("[100,200]", "[100,200]"),
                            ("[100", "[100, 200]"), ("1,", "f(1,2)")]:
            with self.subTest(quote=quote, text=text):
                self.assertTrue(packet.has_quote(quote, text))


class SecretNames(Lab):
    NAMES = ["id_ed25519", "id_ecdsa", "id_dsa", "deploy_key", "putty.ppk", "AuthKey.p8", ".htpasswd",
             ".git-credentials", ".pgpass", ".dockercfg", "infra/terraform.tfvars", "infra/x.auto.tfvars.json",
             ".kube/config"]

    def test_common_key_and_credential_files_are_never_copied(self):  # F202
        self.make({name: "TOPSECRET\n" for name in self.NAMES})
        code, row, body = self.build("ok.py " + " ".join(f"{n}:1" for n in self.NAMES))
        self.assertEqual((code, row["files"]), (0, ["ok.py"]), row)
        self.assertNotIn("TOPSECRET", body)
        for name in self.NAMES:
            self.assertIn(f"`{name}:1`: looks like a secret; not opened", body)

    def test_ordinary_names_near_them_are_still_read(self):
        for name in ("id_map.py", "primary_key.py", "deploy_key.py", "variables.tf", "terraform.tfvars.example"):
            self.assertFalse(packet.looks_secret(name), name)


class LongRuns(unittest.TestCase):
    def test_a_long_run_of_punctuation_in_a_brief_does_not_hang(self):  # F203
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import packet\n"
                "for unit in ('#', '{}', 'a#', '#/'):\n"
                "    text = unit * (60000 // len(unit)) + ' src/a.py:3'\n"
                "    assert packet.mentions(text)[-1][1:] == ('src/a.py', 3), unit\n")
        subprocess.run([sys.executable, "-B", "-c", code, str(SCRIPTS)], check=True, timeout=30)

    def test_deep_and_long_names_are_still_whole(self):
        path = "/".join(["d" * 200 + "#1"] * 5 + ["d"] * 100 + ["a.py"])
        self.assertEqual(packet.mentions(f"see {path}:7 now"), [(f"{path}:7", path, 7)])


class BatchWork(Lab):
    def test_a_test_file_is_located_once_per_batch(self):  # F204
        self.make({f"tests/test_{i}.py": "nothing\n" * 50 for i in range(10)})
        self.make({"tests/test_ok.py": "import ok\n" + "x\n" * 50})
        with unittest.mock.patch.object(packet, "locate", wraps=packet.locate) as locate:
            code, rows, _ = self.batch(["ok.py"] * 4)
        self.assertEqual((code, [r["tests"] for r in rows]), (0, [["tests/test_ok.py"]] * 4))
        self.assertEqual(locate.call_count, 11 + 4)  # each test file once, and each brief's own mention

    def test_a_file_that_only_holds_the_stem_inside_a_word_is_no_mention(self):  # F205
        self.make({"tests/test_a.py": "token = 1\n", "tests/test_b.py": "token\n" + "ok ok\n" * 9})
        found = packet.test_mentions(self.root, packet.walk(self.root), ["tests/*.py"], {"ok.py": [None]})
        self.assertEqual(found, [("tests/test_b.py", [(n, "ok ok") for n in range(2, 7)])])

    def test_a_test_file_changed_or_removed_during_a_batch_is_seen(self):
        self.make({"tests/test_ok.py": "import ok\n", "tests/test_b.py": "import ok\n"})
        batch = packet.Batch()
        tree = batch.tree_for(self.root)
        found = lambda: packet.test_mentions(self.root, tree, ["tests/*.py"], {"ok.py": [None]}, batch)
        self.assertEqual(len(found()), 2)
        (self.root / "tests/test_b.py").unlink()
        self.make({"tests/test_ok.py": "import ok  # new\n"})
        self.assertEqual(found(), [("tests/test_ok.py", [(1, "import ok  # new")])])
        (self.root / "tests/test_ok.py").write_bytes(b"ok" * packet.MAX_FILE_BYTES)
        self.assertEqual(found(), [])

    def test_a_prose_label_does_not_list_the_root_again(self):  # F209
        with unittest.mock.patch.object(packet, "walk", wraps=packet.walk) as walk:
            code, rows, _ = self.batch(["Step:2 ok.py"] * 4)
        self.assertEqual((code, walk.call_count), (0, 1), rows)

    def test_a_missing_path_gets_a_fresh_listing_only_when_the_listing_is_old(self):  # F209
        with unittest.mock.patch.object(packet, "walk", wraps=packet.walk) as walk:
            code, rows, _ = self.batch(["old/ok.py"] * 4)
        self.assertEqual((code, walk.call_count), (0, 4), rows)


class ManyTests(Lab):
    def setUp(self):
        super().setUp()
        self.make({f"tests/test_number_{i:03}.py": "import ok  # a test that touches it\n" for i in range(400)})

    def test_notes_on_dropped_tests_do_not_push_out_the_named_code(self):  # F208
        code, row, body = self.build("ok.py:2", "--max-bytes", "8000")
        self.assertEqual((code, row["files"]), (0, ["ok.py"]), row["error"])
        self.assertIn("    2  two", body)
        self.assertEqual(len(row["dropped"]) + len(row["tests"]), 400)
        self.assertTrue(row["tests"])
        self.assertIn(f"- {len(row['dropped']) - 10} more test files: dropped for size", body)
        self.assertEqual(body.count("(test mentions): dropped for size"), 10)
        self.assertLessEqual(row["bytes"], 8000)

    def test_dropping_many_tests_takes_a_few_renders(self):  # F207
        with unittest.mock.patch.object(packet, "render", wraps=packet.render) as render:
            code, row, _ = self.build("ok.py:2", "--max-bytes", "8000")
        self.assertEqual(code, 0, row)
        self.assertGreater(len(row["dropped"]), 200)
        self.assertLess(render.call_count, 25)

    def test_no_more_is_dropped_than_must_be(self):
        code, row, _ = self.build("ok.py:2", "--max-bytes", "8000")
        self.assertEqual(code, 0, row)
        mention = lambda rel: (rel, "", [(f"`{rel}`", [(1, "import ok  # a test that touches it")])])
        back = row["dropped"][-1].split()[0]  # the last test dropped, put back
        labels = [f"`{d.split()[0]}` (test mentions)" for d in row["dropped"][:-1]]
        text = packet.render("brief.md", "2026-12-03 21:10 UTC", [],
                             [("ok.py", "", [("`ok.py` lines 1-3 of 3", [(1, "one"), (2, "two"), (3, "three")])])],
                             [mention(rel) for rel in [*row["tests"], back]], {}, {},
                             packet.short_list(labels, len(labels)), 8000)
        self.assertGreater(len(text.encode("utf-8")), 8000)


class Writing(Lab):
    def test_the_brief_is_never_overwritten_by_its_own_packet(self):  # F210, third report
        brief = self.tmp / "PREFETCH.md"
        old = packet.MARKER + "\nsee ok.py\n"
        brief.write_text(old, encoding="utf-8")
        code, rows, _ = self.main("--root", self.root, "--brief", brief)
        self.assertEqual((code, brief.read_text(encoding="utf-8")), (1, old))
        self.assertIn("the brief itself", rows[0]["error"])

    def test_a_failed_write_leaves_the_old_packet_whole(self):  # F211
        self.build("ok.py")
        out = self.tmp / "PREFETCH.md"
        old, real = out.read_bytes(), Path.write_bytes

        def full_disk(path, data):
            real(path, data[:10])
            raise OSError(28, "No space left on device")
        with unittest.mock.patch.object(Path, "write_bytes", full_disk):
            code, rows, _ = self.main("--root", self.root, "--brief", self.tmp / "brief.md")
        self.assertEqual((code, rows[0]["ok"], out.read_bytes()), (1, False, old))
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["PREFETCH.md", "brief.md", "root"])

    def test_a_packet_a_reader_holds_open_is_still_replaced(self):
        self.build("ok.py")
        with open(self.tmp / "PREFETCH.md", "rb"):
            code, row, body = self.build("ok.py:2", "--command", "new command")
        self.assertEqual(code, 0, row)
        self.assertIn("new command", body)

    def test_a_link_loop_is_a_note_and_the_batch_goes_on(self):  # F211, second report
        real = Path.resolve

        def resolve(path, strict=False):
            if path.name == "test_loop.py":
                raise RuntimeError("Symlink loop from " + str(path))
            return real(path, strict)
        self.make({"tests/test_loop.py": "import ok\n"})
        with unittest.mock.patch.object(Path, "resolve", resolve):
            code, rows, _ = self.batch(["ok.py tests/test_loop.py", "ok.py"])
        self.assertEqual((code, [r["files"] for r in rows]), (0, [["ok.py"]] * 2), rows)
        self.assertIn("`tests/test_loop.py`: not found", (self.tmp / "o0.md").read_text(encoding="utf-8"))


class ListLines(Lab):
    def test_a_raw_unicode_separator_inside_a_json_string_does_not_cut_the_line(self):  # F212
        code, rows, err = self.batch(["ok.py"], commands=["echo a\u2028b\u2029c\x85d"])
        self.assertEqual(code, 0, err)
        self.assertIn("echo a\u2028b", (self.tmp / "o0.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
