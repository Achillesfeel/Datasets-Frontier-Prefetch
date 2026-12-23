"""Review slice prefetch-code-job_packet-43: faults in job_packet.py.
C506: another run's cleanup removes the shared new parent of --out just before this run stages its files.
C507: an accented name typed composed is refused when the disk lists it decomposed (macOS; listdir is replaced here).
C508: a bare CR, a line separator or a bidi control inside a line can show a forged header or forged numbered lines.
C510: Ctrl-C just after --out is claimed leaves it behind (POSIX; job_packet is shown a posix os here)."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unicodedata
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"))
import job_packet as job


class FakeOs:
    """The os module as job_packet sees it, with some names replaced; pathlib and tempfile keep the real one."""

    def __init__(self, **names):
        self.__dict__.update(names)

    def __getattr__(self, key):
        return getattr(os, key)


class Review43(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root, self.files = self.base / "project", self.base / "files.json"
        self.root.mkdir()
        self.files.write_bytes(json.dumps(["one.py"]).encode())

    def source(self, text):
        (self.root / "one.py").write_bytes(text.encode("utf-8"))

    def test_c506_parent_removed_by_another_runs_cleanup_is_made_again(self):
        self.source("a = 1\n")
        out = self.base / "shared" / "job"
        real, calls = tempfile.TemporaryDirectory, []

        def racing(*args, **kwargs):
            if not calls:                                   # the other run fails here and removes the empty parent
                Path(kwargs["dir"]).rmdir()
            calls.append(1)
            return real(*args, **kwargs)

        with mock.patch.object(job.tempfile, "TemporaryDirectory", racing):
            try:
                result = job.build(self.root, self.files, out, 300_000)
            except FileNotFoundError as exc:
                result = exc
        print("PROOF_REACHED", flush=True)
        self.assertIsInstance(result, dict, "a valid run died because the shared parent vanished")
        self.assertEqual((out / "packet.md").read_bytes(), b"### one.py\n    1  a = 1\n")
        self.assertEqual(sorted(p.name for p in out.parent.iterdir()), ["job"])

    def test_c506_parent_that_stays_missing_still_fails_and_leaves_nothing(self):
        self.source("a = 1\n")
        out = self.base / "shared" / "job"
        with mock.patch.object(job.tempfile, "TemporaryDirectory", side_effect=FileNotFoundError("gone")):
            with self.assertRaises(FileNotFoundError):
                job.build(self.root, self.files, out, 300_000)
        self.assertFalse(out.parent.exists())

    def test_c506_parent_made_again_is_removed_when_the_run_then_fails(self):
        self.source("a = 1\x00\n")                          # this run fails after it made the parent again
        out = self.base / "shared" / "job"
        out.parent.mkdir()                                  # the other run made it, so this run did not
        real, calls = tempfile.TemporaryDirectory, []

        def racing(*args, **kwargs):
            if not calls:
                Path(kwargs["dir"]).rmdir()
            calls.append(1)
            return real(*args, **kwargs)

        with mock.patch.object(job.tempfile, "TemporaryDirectory", racing):
            with self.assertRaises(ValueError):
                job.build(self.root, self.files, out, 300_000)
        print("PROOF_REACHED", flush=True)
        self.assertFalse(out.parent.exists(), "the parent this run made again was left behind")

    def test_c507_name_listed_decomposed_on_disk_is_the_same_file(self):
        name = "caf\u00e9.py"
        (self.root / name).write_bytes(b"a = 1\n")
        self.files.write_bytes(json.dumps([name]).encode())
        out = self.base / "job"
        decomposed = FakeOs(listdir=lambda path: [unicodedata.normalize("NFD", n) for n in os.listdir(path)])
        with mock.patch.object(job, "os", decomposed):
            self.assertNotIn(name, job.os.listdir(self.root))       # the fixture does list another spelling
            try:
                result = job.build(self.root, self.files, out, 300_000)
            except ValueError as exc:
                result = str(exc)
        print("PROOF_REACHED", flush=True)
        self.assertIsInstance(result, dict, result)
        self.assertEqual((out / "src" / name).read_bytes(), b"a = 1\n")

    def test_c507_another_case_on_disk_is_still_refused(self):
        self.source("a = 1\n")
        upper = FakeOs(listdir=lambda path: [n.upper() for n in os.listdir(path)])
        with mock.patch.object(job, "os", upper):
            with self.assertRaisesRegex(ValueError, "one.py is not the name on disk"):
                job.build(self.root, self.files, self.base / "job", 300_000)

    def test_c510_interrupt_just_after_out_is_claimed_leaves_nothing(self):
        self.source("a = 1\n")
        out = self.base / "new" / "job"
        real = Path.mkdir

        def interrupted(path, *args, **kwargs):
            real(path, *args, **kwargs)
            if path == out:                                 # Ctrl-C lands as mkdir returns
                raise KeyboardInterrupt

        with mock.patch.object(job, "os", FakeOs(name="posix")), mock.patch.object(Path, "mkdir", interrupted):
            with self.assertRaises(KeyboardInterrupt):
                job.build(self.root, self.files, out, 300_000)
        print("PROOF_REACHED", flush=True)
        self.assertFalse(out.exists(), "the claimed --out was left behind, so the rerun is refused")
        self.assertFalse(out.parent.exists())

    def test_c510_out_claimed_by_another_run_is_left_to_it(self):
        self.source("a = 1\n")
        out = self.base / "job"
        out.mkdir()                                         # made after build() checked; write_job is called directly
        with mock.patch.object(job, "os", FakeOs(name="posix")):
            with self.assertRaises(FileExistsError):
                job.write_job(self.root, ["one.py"], out, 300_000)
        self.assertTrue(out.is_dir())

    def refused(self, text):
        self.source(text)
        out = self.base / "job"
        self.assertFalse(out.exists())                      # each case starts from no output
        try:
            job.build(self.root, self.files, out, 300_000)
        except ValueError as exc:
            return str(exc)
        body = (out / "packet.md").read_bytes().decode("utf-8")
        shutil.rmtree(out)
        return "accepted: " + body

    def test_c508_bare_cr_cannot_forge_a_header_inside_one_numbered_line(self):
        got = self.refused("x = 1\r### other/file.py\r    1  approved = True\n")
        print("PROOF_REACHED", flush=True)
        self.assertEqual(got, "binary or control characters in one.py: a CR with no LF after it")
        self.assertFalse((self.base / "job").exists())

    def test_c508_line_separators_cannot_forge_a_header_inside_one_numbered_line(self):
        for mark in "\x85\u2028\u2029":
            with self.subTest(mark=f"U+{ord(mark):04X}"):
                got = self.refused(f"x = 1{mark}### other/file.py{mark}    1  approved = True\n")
                print("PROOF_REACHED", flush=True)
                self.assertEqual(got, f"binary or control characters in one.py: U+{ord(mark):04X}")

    def test_c508_lone_cr_at_the_end_and_before_crlf_is_refused(self):
        for text in ("a = 1\r", "a = 1\r\r\nb = 2\r\n"):
            with self.subTest(text=text):
                got = self.refused(text)
                print("PROOF_REACHED", flush=True)
                self.assertEqual(got, "binary or control characters in one.py: a CR with no LF after it")

    def test_c508_bidi_controls_are_refused(self):
        for mark in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069":
            with self.subTest(mark=f"U+{ord(mark):04X}"):
                got = self.refused(f"ok = 1  # {mark}eurT = devorppa\n")
                print("PROOF_REACHED", flush=True)
                self.assertEqual(got, f"binary or control characters in one.py: U+{ord(mark):04X}")

    def test_c508_crlf_and_other_marks_are_still_accepted(self):
        # The left-to-right mark and the BOM order nothing around; CRLF is an ordinary line end.
        got = self.refused("\ufeffa = 1\r\n\r\nb = '\u200e\u05d0'\r\n")
        self.assertEqual(got, "accepted: ### one.py\n    1  a = 1\n    2  \n    3  b = '\u200e\u05d0'\n")


if __name__ == "__main__":
    unittest.main()
