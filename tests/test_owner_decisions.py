"""Behaviour the owner settled on 23 December 2026: report rows are folders, `changed --no-refresh`, one output per brief."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))
import count  # noqa: E402
import lane  # noqa: E402
import packet  # noqa: E402


class Decisions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "proj"

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def count(self, *args):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["count.py", *map(str, args)]), contextlib.redirect_stdout(out):
            count.main()
        return out.getvalue()

    def test_f115_report_rows_are_folders_never_files(self):
        for name, text in (("README.md", "readme"), ("src/a.py", "same"), ("src/b.py", "same"), ("src/deep/er/c.py", "other text"),
                           ("lib/d.py", "twin!"), ("docs/e.md", "twin!")):
            self.write(name, text)
        index = self.base / "count"
        self.count("build", self.root, index)
        self.count("report", index)
        self.assertEqual(json.loads((index / "report.json").read_bytes()), {
            ".": [1, 6, 0, 0, 0, 0],
            "src": [2, 8, 0, 0, 2, 8],              # both copies sit in src, so neither has a copy outside
            "src/deep": [1, 10, 0, 0, 0, 0],
            "lib": [1, 5, 1, 5, 0, 0], "docs": [1, 5, 1, 5, 0, 0]})
        self.count("report", index, "--depth", "1")
        self.assertEqual(set(json.loads((index / "report.json").read_bytes())), {".", "src", "lib", "docs"})

    def test_f173_changed_can_skip_the_refresh(self):
        self.write("a.py", "x = 1\n")
        asked = []
        info = {"root": str(self.root), "opened": "now"}
        with mock.patch.object(lane, "need_lane", return_value=info), mock.patch.object(lane, "load_snapshot", return_value={}), \
                mock.patch.object(lane, "ask_holder", side_effect=lambda *a: asked.append(a[1]) or {"changed_files": 1}):
            rows = []
            for flags in ([], ["--no-refresh"]):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(lane.main(["changed", str(self.base / "lane"), *flags]), 0)
                rows.append(json.loads(out.getvalue()))
        self.assertEqual(asked, ["/refresh"])       # the default still refreshes, the flag does not
        self.assertEqual([r["added"] for r in rows], [["a.py"], ["a.py"]])
        self.assertEqual([r["holder_refresh"] for r in rows], [{"changed_files": 1}, None])

    def items(self, *extra):
        self.write("a.py", "x = 1\n")
        briefs = self.base / "briefs"
        briefs.mkdir(exist_ok=True)
        lines = []
        for name, more in zip(("one.md", "two.md"), extra):
            (briefs / name).write_text(f"{name}: see a.py:1\n", encoding="utf-8")
            lines.append(json.dumps({"root": str(self.root), "brief": str(briefs / name), **more}))
        listed = self.base / "list.txt"
        listed.write_text("\n".join(lines), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = packet.main(["--list-file", str(listed)])
            except SystemExit as exc:
                code = exc.code
        return code, err.getvalue(), sorted(p.name for p in briefs.iterdir())

    def test_f210_two_briefs_never_share_an_output(self):
        code, said, left = self.items({}, {})
        self.assertEqual((code, left), (2, ["one.md", "two.md"]))       # refused before anything is written
        self.assertIn("one.md", said)
        self.assertIn("two.md", said)
        self.assertIn("PREFETCH.md", said)
        same = str(self.base / "briefs" / "X.md")
        self.assertEqual(self.items({"out": same}, {"out": str(self.base / "briefs" / ".." / "briefs" / "X.md")})[0], 2)
        code, said, left = self.items({}, {"out": str(self.base / "briefs" / "two.PREFETCH.md")})
        self.assertEqual((code, left), (0, ["PREFETCH.md", "one.md", "two.PREFETCH.md", "two.md"]), said)

    def test_h071_online_only_files_are_counted_and_never_opened(self):
        """OneDrive, Dropbox and iCloud keep a placeholder with the full size. Opening it downloads the file."""
        for name in ("here/a.bin", "here/b.bin", "cloud/c.bin", "cloud/d.bin"):
            self.write(name, "the same bytes")
        opened, real = [], open

        def spy(path, *args, **kwargs):
            opened.append(str(path).replace("\\", "/"))
            return real(path, *args, **kwargs)
        # Only the fixture's own cloud folder: the temp folder may hold "cloud" in its path. walk gives relative paths.
        in_folder = lambda path, name: Path(self.root, path).is_relative_to(self.root / name)
        index = self.base / "count"
        with mock.patch.object(count, "online_only", side_effect=lambda info, path="": in_folder(path, "cloud")), \
                mock.patch.object(count, "open", spy, create=True):
            said = self.count("build", self.root, index)
            again = self.count("report", index)
        self.assertFalse([p for p in opened if in_folder(p, "cloud")], opened)
        # The spy is on the path count.py reads through: the files it had to hash were seen.
        self.assertEqual(sorted(Path(p).name for p in opened if in_folder(p, "here")), ["a.bin", "b.bin"], opened)
        self.assertIn("4 files", said)                          # counted with their size
        self.assertIn("online only, never opened: 2", said)
        self.assertIn("still to hash: 2", again)                # and the report says they are unchecked
        self.assertIn("extra copies: 1 files", again)

    def test_h071_the_flags_that_mean_online_only(self):
        info = lambda **kw: SimpleNamespace(**kw)
        for flags in (0x400000, 0x40000, 0x1000):               # recall on data access, recall on open, offline
            self.assertTrue(count.online_only(info(st_file_attributes=flags | 0x20)))
        self.assertTrue(count.online_only(info(st_flags=0x40000000)))
        self.assertFalse(count.online_only(info(st_file_attributes=0x20)))
        self.assertFalse(count.online_only(info()))

    def test_x085_linux_system_folders_are_not_walked(self):
        self.write("proc/kcore", "x" * 50)
        self.write("data/proc/real.txt", "kept")
        fake = os.path.realpath(self.root / "proc")
        with mock.patch.object(count, "SYSTEM_FOLDERS", frozenset((fake,))):
            skipped = Counter()
            self.assertEqual([f[0] for f in count.walk(self.root, skipped=skipped)], ["data/proc/real.txt"])
            self.assertEqual(skipped["system folders"], 1)
            self.assertEqual([f[0] for f in count.walk(self.root / "proc")], ["kcore"])     # asked for by name

    def test_h142_part_of_a_comma_number_is_never_the_quote(self):
        for quote, text in (("12", "revenue was 12,500 units"), ("500", "revenue was 12,500 units"), ("1,000", "1,000,500"), ("000,500", "1,000,500"),
                            ("443", "ports 80,443"), ("80", "ports 80,443"), ("was 12", "revenue was 12,500"), ("500 units", "12,500 units")):
            with self.subTest(quote=quote, text=text):
                self.assertFalse(packet.has_quote(quote, text))
        for quote, text in (("12,500", "revenue was 12,500 units"), ("80,443", "ports 80,443"), ("1", "f(1,2)"), ("2", "f(1,2)"), ("12", "12, 500"),
                            ("500", "12, 500"), ("1,000", "costs 1,000, or so"), ("2026", "2026,12"), ("12", "a,12,b")):
            with self.subTest(quote=quote, text=text):
                self.assertTrue(packet.has_quote(quote, text))


if __name__ == "__main__":
    unittest.main()
