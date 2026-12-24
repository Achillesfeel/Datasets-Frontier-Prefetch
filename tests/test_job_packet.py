"""Tests for job_packet.py. Offline."""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

import pytest

import job_packet
import job_packet as job
import packet


CLOUD = 0x9000001A          # IO_REPARSE_TAG_CLOUD_1, a OneDrive placeholder
JUNCTION = 0xA0000003       # IO_REPARSE_TAG_MOUNT_POINT


class Info:
    """A real lstat result that also reports a Windows reparse point with the given tag."""
    def __init__(self, real, tag):
        self.real = real
        self.st_file_attributes = stat.FILE_ATTRIBUTE_REPARSE_POINT
        self.st_reparse_tag = tag

    def __getattr__(self, name):
        return getattr(self.real, name)


def test_non_link_reparse_point_is_accepted(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "project"
    root.mkdir()
    target = root / "one.py"
    target.write_bytes(b"a = 1\n")
    real_lstat = Path.lstat
    tag = [CLOUD]
    monkeypatch.setattr(Path, "lstat", lambda self: Info(real_lstat(self), tag[0]))

    assert job.checked_path(target, root) == target      # a cloud placeholder is not a link

    tag[0] = JUNCTION
    with pytest.raises(ValueError, match="link or junction: one.py"):
        job.checked_path(target, root)


def test_wrong_case_spelling_rejected(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    root, files, out = base / "project", base / "files.json", base / "job"
    root.mkdir()
    (root / "label.txt").write_bytes(b"a = 1\n")
    files.write_bytes(json.dumps(["Label.txt"]).encode())
    real_checked, real_read = job.checked_path, job.read_file

    def checked(path, base=None):
        # A case-insensitive POSIX volume: resolve() keeps the caller's spelling.
        return real_checked(path) if base is None else path

    def read(path):
        # The same volume opens the file whatever the case of the name.
        if path.name == "Label.txt":
            path = path.with_name("label.txt")
        return real_read(path)

    monkeypatch.setattr(job, "checked_path", checked)
    monkeypatch.setattr(job, "read_file", read)
    real_exists = os.path.lexists                    # and says the name is there: a Linux disk would not
    monkeypatch.setattr(job.os.path, "lexists", lambda p: real_exists(p) or Path(p).name.lower() in map(str.lower, os.listdir(Path(p).parent)))
    with pytest.raises(ValueError, match="unexpected resolved path"):
        job.build(root, files, out, 300_000)
    assert not out.exists()


CLOUD_TAG = 0x9000001A          # IO_REPARSE_TAG_CLOUD_1, as on OneDrive Files On-Demand
JUNCTION_TAG = 0xA0000003       # IO_REPARSE_TAG_MOUNT_POINT


def test_cloud_reparse_point_is_not_a_link(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "project"
    root.mkdir()
    (root / "one.py").write_bytes(b"a = 1\n")
    tag = [CLOUD_TAG]
    real_lstat = Path.lstat

    def fake_lstat(self):
        info = real_lstat(self)
        attributes = getattr(info, "st_file_attributes", 0) | stat.FILE_ATTRIBUTE_REPARSE_POINT
        return types.SimpleNamespace(st_mode=info.st_mode, st_file_attributes=attributes, st_reparse_tag=tag[0])

    monkeypatch.setattr(Path, "lstat", fake_lstat)

    # A cloud placeholder is a reparse point but not a link: it must be accepted.
    assert job.checked_path(root) == root
    assert job.checked_path(root / "one.py", root) == root / "one.py"

    # A junction is still refused.
    tag[0] = JUNCTION_TAG
    with pytest.raises(ValueError, match="link or junction"):
        job.checked_path(root)
    with pytest.raises(ValueError, match="link or junction"):
        job.checked_path(root / "one.py", root)


def test_rejects_name_not_spelled_as_on_disk(tmp_path, monkeypatch):
    base = Path(tmp_path).resolve()
    root = base / "project"
    (root / "src").mkdir(parents=True)
    (root / "readme.md").write_bytes(b"hello\n")
    (root / "src" / "main.py").write_bytes(b"x = 1\n")
    # Simulate a case-insensitive volume whose resolve() keeps the typed spelling (macOS APFS):
    # the path comes back as typed and the read succeeds whatever the case.
    monkeypatch.setattr(job, "checked_path", lambda path, base=None: path)
    monkeypatch.setattr(job, "read_file", lambda path: b"x = 1\n")
    # Such a volume says the name is there, too: a Linux disk would not.
    real_exists = os.path.lexists
    monkeypatch.setattr(job.os.path, "lexists", lambda p: real_exists(p) or Path(p).name.lower() in map(str.lower, os.listdir(Path(p).parent)))

    good = job.write_job(root, ["readme.md", "src/main.py"], base / "good", 300_000)
    assert good["files"] == 2
    assert (base / "good" / "src" / "src" / "main.py").is_file()

    for i, name in enumerate(["README.MD", "SRC/main.py", "src/Main.py"]):
        out = base / f"bad{i}"
        with pytest.raises(ValueError, match="unexpected resolved path"):
            job.write_job(root, [name], out, 300_000)
        assert not out.exists()


def test_reserved_name_message_says_why(tmp_path):
    files = tmp_path.resolve() / "files.json"
    files.write_bytes(json.dumps(["one.py", "drivers/i2c/aux.c"]).encode())
    # Still rejected on every OS, but the message must name the cause.
    with pytest.raises(ValueError) as caught:
        job.file_list(files)
    message = str(caught.value)
    assert message.startswith("invalid relative path at entry 2 in --files")
    assert "Windows reserved" in message
    # Other invalid entries keep the plain message.
    files.write_bytes(json.dumps(["bad./one.py"]).encode())
    with pytest.raises(ValueError) as caught:
        job.file_list(files)
    assert str(caught.value) == "invalid relative path at entry 1 in --files"
    assert job.reserved_part("nul") and not job.reserved_part("one.py")


def test_unicode_forms_are_duplicates(tmp_path):
    files = tmp_path / "files.json"
    composed, decomposed = "caf\u00e9.py", "cafe\u0301.py"
    assert composed != decomposed
    # Distinct names are still accepted.
    files.write_bytes(json.dumps([composed, "cafe.py"]).encode())
    assert job.file_list(files) == [composed, "cafe.py"]
    # The same name in two Unicode forms is one file on APFS: refuse it up front.
    files.write_bytes(json.dumps([composed, decomposed]).encode())
    with pytest.raises(ValueError, match="duplicate path"):
        job.file_list(files)


def test_case_mismatch_rejected_when_resolve_keeps_spelling(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    root, files, out = base / "project", base / "files.json", base / "job"
    (root / "src").mkdir(parents=True)
    (root / "src" / "Main.py").write_bytes(b"a = 1\n")
    if not (root / "src" / "main.py").exists():
        pytest.skip("needs a volume that ignores case")
    # POSIX resolve() follows links but never returns the on-disk spelling; simulate that on Windows.
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: Path(os.path.abspath(self)))

    files.write_bytes(json.dumps(["src/main.py"]).encode())
    with pytest.raises(ValueError, match="unexpected resolved path"):
        job.build(root, files, out, 300_000)
    assert not out.exists()

    files.write_bytes(json.dumps(["src/Main.py"]).encode())
    result = job.build(root, files, out, 300_000)
    assert result["files"] == 1
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert list(manifest["files"]) == ["src/Main.py"]
    assert os.listdir(out / "src" / "src") == ["Main.py"]


def test_job_folder_is_private(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    root, files, out = base / "project", base / "files.json", base / "job"
    root.mkdir()
    (root / "one.py").write_bytes(b"a = 1\n")
    files.write_bytes(b'["one.py"]')
    # Windows stores no POSIX modes, so model them: mkdir under umask 022, chmod sets, rename carries.
    modes = {}
    real_mkdir, real_rename, real_chmod = Path.mkdir, Path.rename, os.chmod

    def mkdir(self, mode=0o777, parents=False, exist_ok=False):
        new = not self.exists()
        real_mkdir(self, mode, parents, exist_ok)
        if new:
            modes[self] = mode & ~0o022

    def chmod(path, mode, **kwargs):
        real_chmod(path, mode, **kwargs)
        if not isinstance(path, int):
            modes[Path(path)] = stat.S_IMODE(mode)

    def rename(self, target):
        result = real_rename(self, target)
        modes[Path(target)] = modes[self]
        return result

    monkeypatch.setattr(Path, "mkdir", mkdir)
    monkeypatch.setattr(os, "chmod", chmod)
    monkeypatch.setattr(Path, "rename", rename)
    job.build(root, files, out, 300_000)
    monkeypatch.undo()

    assert (out / "src" / "one.py").read_bytes() == b"a = 1\n"
    assert (out / "packet.md").is_file() and (out / "manifest.json").is_file()
    # No group or other access to the folder means no way to reach any file in it.
    assert oct(modes[out] & 0o077) == oct(0), f"job folder mode is {oct(modes[out])}"
    if os.name == "posix":
        assert stat.S_IMODE(out.stat().st_mode) & 0o077 == 0


class PosixOs:
    """The os module as job_packet sees it on Linux or macOS; pathlib and tempfile keep the real one."""
    name = "posix"

    def __getattr__(self, key):
        return getattr(os, key)


def test_out_made_after_check_is_not_replaced(tmp_path, monkeypatch):
    real_rename = Path.rename

    def posix_rename(self, target):
        # POSIX rename() silently replaces an existing empty directory.
        target = Path(target)
        if target.is_dir() and not any(target.iterdir()):
            target.rmdir()
        return real_rename(self, target)

    monkeypatch.setattr(job, "os", PosixOs())
    monkeypatch.setattr(Path, "rename", posix_rename)
    base = tmp_path.resolve()
    root, out = base / "project", base / "job"
    root.mkdir()
    (root / "one.py").write_bytes(b"a = 1\n")

    # OUT appears as an empty folder after build() checked that it did not exist.
    out.mkdir()
    with pytest.raises(FileExistsError):
        job.write_job(root, ["one.py"], out, 300_000)
    assert out.is_dir() and not any(out.iterdir())
    assert sorted(p.name for p in base.iterdir()) == ["job", "project"]   # no staging folder left, under any name

    # A new OUT still works under the same POSIX conditions.
    out.rmdir()
    result = job.write_job(root, ["one.py"], out, 300_000)
    assert result["files"] == 1
    assert (out / "packet.md").is_file() and (out / "src" / "one.py").read_bytes() == b"a = 1\n"


class JobPacket(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root, self.files, self.out = base / "project", base / "files.json", base / "job"
        self.root.mkdir()
        (self.root / "one.py").write_bytes(b"a = 1\r\n\r\nb = 2")
        self.select(["one.py"])

    def select(self, names):
        self.files.write_bytes(json.dumps(names).encode())

    def cli(self, *more):
        return subprocess.run([sys.executable, "-I", "-B", job.__file__, "--root", self.root,
                               "--files", self.files, "--out", self.out, *more], capture_output=True, timeout=15)

    def rejected(self, names, error, max_bytes=300_000):
        self.select(names)
        with self.assertRaisesRegex((ValueError, OSError), error):
            job.build(self.root, self.files, self.out, max_bytes)
        self.assertFalse(self.out.exists())

    def test_cli_whole_files_exact_byte_boundary_and_independent_copy(self):
        name = "sub dir/notes.md"
        (self.root / name).parent.mkdir()
        value = "café" * 100
        (self.root / name).write_bytes((value + "\n").encode("utf-8-sig"))
        self.select([name, "one.py"])
        expected = (f"### {name}\n    1  {value}\n### one.py\n    1  a = 1\n    2  \n    3  b = 2\n").encode()
        failure = self.cli("--max-bytes", str(len(expected) - 1))
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn(b"exceeds", failure.stderr)
        self.assertFalse(self.out.exists())
        result = self.cli("--max-bytes", str(len(expected)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["bytes"], len(expected))
        self.assertEqual((self.out / "packet.md").read_bytes(), expected)
        hashes = {}
        for rel in (name, "one.py"):
            copy, original = self.out / "src" / rel, self.root / rel
            self.assertFalse(copy.samefile(original))
            self.assertEqual(copy.read_bytes(), original.read_bytes())
            hashes[rel] = hashlib.sha256(original.read_bytes()).hexdigest()
        self.assertEqual(json.loads((self.out / "manifest.json").read_bytes()),
                         dict(files=hashes, packet_sha256=hashlib.sha256(expected).hexdigest(), bytes=len(expected)))

    def test_bad_lists_and_unsafe_paths(self):
        for names in ([], {}, [1], [""], ["one.py", "ONE.py"], ["one.py", "one.py"], ["a/../one.py"],
                      ["./one.py"], ["C:/one.py"], ["/one.py"], ["a//b"], ["a\\b"], ["one.py:stream"],
                      ["one\n### other.py"], ["nul.txt"]):
            with self.subTest(names=names):
                self.rejected(names, "list|duplicate|invalid")
        self.files.write_bytes(b"[")
        self.assertNotEqual(self.cli().returncode, 0)
        self.assertFalse(self.out.exists())

    def test_secret_and_cache_paths_rejected_before_read(self):
        for name in (".env.dev", "credentials.json", "some/key.pem", ".SSH/x", "credentials/x",
                     ".git/config", ".cache/x", "node_modules/lib.js", "a/__pycache__/x"):
            with self.subTest(name=name):
                self.rejected([name], "excluded")

    def test_no_partial_job_for_a_bad_second_file(self):
        self.rejected(["one.py", "absent"], "absent")
        for data, reason in ((b"x" * 9000 + b"\0", "binary"), (b"\xff", "utf-8")):
            (self.root / "bad").write_bytes(data)
            self.rejected(["one.py", "bad"], reason)
        (self.root / "bad").write_bytes(b"x" * 1_000_001)
        self.rejected(["one.py", "bad"], "file exceeds 1000000 bytes", 5_000_000)     # room in the packet: only the file's own cap refuses

    def test_no_in_tree_or_existing_output(self):
        with self.assertRaisesRegex(ValueError, "outside"):
            job.build(self.root, self.files, self.root / "output", 1000)
        self.out.mkdir()
        self.assertNotEqual(self.cli().returncode, 0)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_linked_directory_even_within_root(self):
        target, link = self.root / "folder", self.root / "link"
        target.mkdir()
        (target / "ok").write_bytes(b"ok")
        try:
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(target), str(link))
            else:
                link.symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError):              # not allowed, or a volume that has no such links
            self.skipTest("host denied creation of the directory link fixture")
        self.rejected(["link/ok"], "link or junction")

    def test_hard_link_to_another_file(self):
        try:
            (self.root / "link.py").hardlink_to(self.root / "one.py")
        except (OSError, NotImplementedError):              # FAT and some network volumes: WinError 1, a plain OSError
            self.skipTest("host denied creation of the hard link fixture")
        self.rejected(["link.py"], "no links")


class FakeOs:
    """The os module as job_packet sees it, with some names replaced; pathlib and tempfile keep the real one."""

    def __init__(self, **names):
        self.__dict__.update(names)

    def __getattr__(self, key):
        return getattr(os, key)


class NamesAndCleanUp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root, self.files = self.base / "project", self.base / "files.json"
        self.root.mkdir()
        self.files.write_bytes(json.dumps(["one.py"]).encode())

    def source(self, text):
        (self.root / "one.py").write_bytes(text.encode("utf-8"))

    def test_parent_removed_by_another_runs_cleanup_is_made_again(self):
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
        self.assertIsInstance(result, dict, "a valid run died because the shared parent vanished")
        self.assertEqual((out / "packet.md").read_bytes(), b"### one.py\n    1  a = 1\n")
        self.assertEqual(sorted(p.name for p in out.parent.iterdir()), ["job"])

    def test_parent_that_stays_missing_still_fails_and_leaves_nothing(self):
        self.source("a = 1\n")
        out = self.base / "shared" / "job"
        with mock.patch.object(job.tempfile, "TemporaryDirectory", side_effect=FileNotFoundError("gone")):
            with self.assertRaises(FileNotFoundError):
                job.build(self.root, self.files, out, 300_000)
        self.assertFalse(out.parent.exists())

    def test_parent_made_again_is_removed_when_the_run_then_fails(self):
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
        self.assertFalse(out.parent.exists(), "the parent this run made again was left behind")

    def test_name_listed_decomposed_on_disk_is_the_same_file(self):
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
        self.assertIsInstance(result, dict, result)
        self.assertEqual((out / "src" / name).read_bytes(), b"a = 1\n")

    def test_another_case_on_disk_is_still_refused(self):
        self.source("a = 1\n")
        upper = FakeOs(listdir=lambda path: [n.upper() for n in os.listdir(path)])
        with mock.patch.object(job, "os", upper):
            with self.assertRaisesRegex(ValueError, "one.py is not the name on disk"):
                job.build(self.root, self.files, self.base / "job", 300_000)

    def test_interrupt_just_after_out_is_claimed_leaves_nothing(self):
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
        self.assertFalse(out.exists(), "the claimed --out was left behind, so the rerun is refused")
        self.assertFalse(out.parent.exists())

    def test_out_claimed_by_another_run_is_left_to_it(self):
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

    def test_bare_cr_cannot_forge_a_header_inside_one_numbered_line(self):
        got = self.refused("x = 1\r### other/file.py\r    1  approved = True\n")
        self.assertEqual(got, "binary or control characters in one.py: a CR with no LF after it")
        self.assertFalse((self.base / "job").exists())

    def test_line_separators_cannot_forge_a_header_inside_one_numbered_line(self):
        for mark in "\x85\u2028\u2029":
            with self.subTest(mark=f"U+{ord(mark):04X}"):
                got = self.refused(f"x = 1{mark}### other/file.py{mark}    1  approved = True\n")
                self.assertEqual(got, f"binary or control characters in one.py: U+{ord(mark):04X}")

    def test_lone_cr_at_the_end_and_before_crlf_is_refused(self):
        for text in ("a = 1\r", "a = 1\r\r\nb = 2\r\n"):
            with self.subTest(text=text):
                got = self.refused(text)
                self.assertEqual(got, "binary or control characters in one.py: a CR with no LF after it")

    def test_bidi_controls_are_refused(self):
        for mark in "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069":
            with self.subTest(mark=f"U+{ord(mark):04X}"):
                got = self.refused(f"ok = 1  # {mark}eurT = devorppa\n")
                self.assertEqual(got, f"binary or control characters in one.py: U+{ord(mark):04X}")

    def test_crlf_and_other_marks_are_still_accepted(self):
        # The left-to-right mark and the BOM order nothing around; CRLF is an ordinary line end.
        got = self.refused("\ufeffa = 1\r\n\r\nb = '\u200e\u05d0'\r\n")
        self.assertEqual(got, "accepted: ### one.py\n    1  a = 1\n    2  \n    3  b = '\u200e\u05d0'\n")


class JobPacketControlCharacters(unittest.TestCase):
    def test_job_packet_refuses_a_form_feed_and_the_separator_characters(self):
        """The line-number tests in test_across_scripts.py leave these out because job_packet refuses them; this is that refusal."""
        for char in ("\x0c", "\x1c", "\x1d", "\x1e"):
            with self.subTest(char=repr(char)), tempfile.TemporaryDirectory() as folder:
                base = Path(folder)
                root = base / "proj"
                root.mkdir()
                (root / "job.py").write_bytes(f"a = 1\nb = 2{char}c\n".encode("utf-8"))
                files = base / "files.json"
                files.write_text(json.dumps(["job.py"]), encoding="utf-8")
                with self.assertRaises(ValueError) as caught:
                    job_packet.build(root, files, base / "job", 300_000)
                self.assertEqual(str(caught.exception), f"binary or control characters in job.py: U+{ord(char):04X}")
                self.assertFalse((base / "job").exists())       # a refused job leaves no packet with drifted numbers


class FileSizeCap(unittest.TestCase):
    def test_a_file_of_exactly_the_cap_is_taken_whole(self):
        """One byte over is refused in another test here; this is the other side of that line."""
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            (base / "root").mkdir()
            (base / "root" / "big.txt").write_bytes(b"x" * 1_000_000)
            (base / "files.json").write_text('["big.txt"]', encoding="utf-8")
            self.assertEqual(packet.MAX_FILE_BYTES, 1_000_000)
            made = job.build(base / "root", base / "files.json", base / "job", 5_000_000)
            self.assertEqual(made["files"], 1)
            self.assertEqual((base / "job" / "src" / "big.txt").stat().st_size, 1_000_000)
