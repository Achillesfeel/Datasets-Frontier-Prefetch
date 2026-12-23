"""Offline acceptance checks for an explicit whole-file job."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"))
import job_packet as job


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


if __name__ == "__main__":
    unittest.main()
