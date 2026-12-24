"""Tests for folder_packet.py. Offline."""
import ast
import codecs
import contextlib
import errno
import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from collections import Counter, namedtuple
from pathlib import Path
from unittest.mock import patch

import pytest

import folder_packet
import folder_packet as fp

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"


def test_out_dir_typed_in_other_case(tmp_path, monkeypatch, capsys):
    root = tmp_path / "proj"
    (root / "packets").mkdir(parents=True)
    (root / "notes.md").write_text("hello\n", encoding="utf-8")
    out = root / "packets" / "proj.md"
    args = ["--out-dir", str(root / "packets"), str(root)]

    assert fp.main(args) == 0
    first = json.loads(capsys.readouterr().out)[0]
    assert first["files"] == 1
    first_text = out.read_text(encoding="utf-8")

    # Simulate a case-insensitive POSIX volume (macOS): resolve() keeps the letter case that
    # was typed, so its text differs from the on-disk name that os.walk yields.
    real = Path.resolve

    def typed_case(self, *a, **k):
        r = real(self, *a, **k)
        return r.with_name("Packets") if r.name == "packets" else r

    monkeypatch.setattr(fp.Path, "resolve", typed_case)

    assert fp.main(args) == 0
    second = json.loads(capsys.readouterr().out)[0]
    assert second["files"] == 1, "the earlier packet was counted as a file of the folder"
    assert second["text_files"] == first["text_files"]
    assert out.read_text(encoding="utf-8") == first_text


class FakePath:
    """os.path as it was before Python 3.12: no isjunction."""
    def __getattr__(self, name):
        if name == "isjunction":
            raise AttributeError(name)
        return getattr(os.path, name)


class FakeOs:
    """Windows, where lstat on the directory named 'locked' is denied."""
    name = "nt"
    path = FakePath()

    def __getattr__(self, name):
        return getattr(os, name)

    def lstat(self, path):
        if os.path.basename(path) == "locked":
            raise PermissionError(13, "Access is denied", str(path))
        return os.lstat(path)


def test_unchecked_directory_is_named_unseen(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    (root / "locked").mkdir(parents=True)
    (root / "a.md").write_text("note\n", encoding="utf-8")
    (root / "locked" / "b.md").write_text("hidden\n", encoding="utf-8")
    monkeypatch.setattr(fp, "os", FakeOs())

    unseen = []
    texts, count, size, kinds, secrets = fp.scan(root, unseen=unseen)
    assert [t[0] for t in texts] == ["a.md"]      # still not walked: it might be a junction
    assert unseen == ["locked"]                   # but it is named, not lost

    text, facts = fp.build(root, fp.DEFAULT_MAX_BYTES, fp.DEFAULT_HEAD)
    assert facts["unreadable_skipped"] == 1
    assert "Could not be listed or measured" in text and "locked" in text


def test_unreadable_output_gives_failed_row(tmp_path, monkeypatch, capsys):
    for name in ("a", "b", "c"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "notes.md").write_text("hello\n", encoding="utf-8")
    out_dir = tmp_path / "packets"
    out_dir.mkdir()
    blocked = out_dir / "b.md"
    blocked.write_text("locked by another process\n", encoding="utf-8")
    real = fp.packet.is_packet

    def is_packet(path, marker):
        # Simulates an output file that exists but cannot be opened (no read permission, or locked).
        if Path(path).name == "b.md":
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, marker)

    monkeypatch.setattr(fp.packet, "is_packet", is_packet)
    code = fp.main(["--out-dir", str(out_dir), str(tmp_path / "a"), str(tmp_path / "b"), str(tmp_path / "c")])
    rows = json.loads(capsys.readouterr().out)
    assert code == 1
    assert [r["ok"] for r in rows] == [True, False, True]
    assert rows[1]["error"]
    assert blocked.read_text(encoding="utf-8") == "locked by another process\n"
    assert (out_dir / "a.md").exists() and (out_dir / "c.md").exists()


def test_failed_write_keeps_old_packet(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "notes.md").write_text("first finding\n", encoding="utf-8", newline="\n")
    out = tmp_path / "packets" / "proj.md"

    row = fp.make(0, root, out, 300_000, 2_500)
    assert row["ok"] is True
    good = out.read_text(encoding="utf-8")
    assert good.startswith(fp.MARKER) and "(Shown:" in good

    def disk_full(path, mode="r", *args, **kwargs):
        # What a full disk does: the file is opened and truncated, part is written, then the write fails.
        f = open(path, mode, *args, **kwargs)
        if "w" in mode:
            real = f.write

            def write(data):
                real(data[:20])
                raise OSError(28, "No space left on device")
            f.write = write
        return f

    with monkeypatch.context() as m:
        m.setattr(fp, "open", disk_full, raising=False)
        row = fp.make(0, root, out, 300_000, 2_500)

    assert row["ok"] is False
    assert "No space left" in row["error"]
    # The earlier good packet is intact, not empty or cut off.
    assert out.read_text(encoding="utf-8") == good
    # No temporary file is left beside it.
    assert [p.name for p in out.parent.iterdir()] == ["proj.md"]
    # A rerun succeeds without anyone deleting anything by hand.
    row = fp.make(0, root, out, 300_000, 2_500)
    assert row["ok"] is True
    assert out.read_text(encoding="utf-8") == good


def test_own_packet_left_out_when_out_dir_case_differs(tmp_path, monkeypatch, capsys):
    root = tmp_path / "proj"
    (root / "packets").mkdir(parents=True)
    (root / "notes.md").write_text("hello notes\n", encoding="utf-8", newline="\n")
    typed = root / "Packets"                      # same directory, other letter case
    if not typed.is_dir():
        pytest.skip("needs a case-insensitive filesystem")
    argv = ["--out-dir", str(typed), str(root)]
    with monkeypatch.context() as m:
        # Linux and macOS: resolve() keeps the letter case that was typed instead of the case on disk.
        m.setattr(fp.Path, "resolve", lambda self, strict=False: Path(os.path.abspath(self)))
        assert fp.main(argv) == 0
        first = json.loads(capsys.readouterr().out)[0]
        assert fp.main(argv) == 0
        second = json.loads(capsys.readouterr().out)[0]
    assert first["files"] == 1
    assert second["files"] == 1, "the earlier packet was counted as folder content"
    assert second["text_files"] == 1
    text = (root / "packets" / "proj.md").read_text(encoding="utf-8")
    assert "### packets/proj.md" not in text


def test_unlistable_root_fails(tmp_path, monkeypatch, capsys):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "notes.md").write_text("hello\n", encoding="utf-8")
    out_dir = tmp_path / "packets"
    real_scandir = os.scandir

    def fake_scandir(path="."):
        # Simulates macOS privacy protection: is_dir() passes, listing the folder fails with EPERM.
        if os.fspath(path) == str(root):
            raise PermissionError(errno.EPERM, "Operation not permitted", str(root))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", fake_scandir)
    code = folder_packet.main(["--out-dir", str(out_dir), "--jsonl", str(root)])
    monkeypatch.undo()
    row = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert row["ok"] is False, row
    assert "cannot list" in row["error"]
    assert code == 1
    assert not (out_dir / "proj.md").exists()


def test_out_dir_typed_in_other_case_packet(tmp_path, monkeypatch, capsys):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "notes.md").write_text("hello\n", encoding="utf-8", newline="\n")

    assert folder_packet.main(["--out-dir", str(root / "packets"), str(root)]) == 0
    first = json.loads(capsys.readouterr().out)[0]
    assert first["files"] == 1
    if not (root / "Packets" / "proj.md").exists():
        pytest.skip("needs a file system that ignores case, as on macOS and Windows")

    # On macOS Path.resolve() follows links but keeps the case the user typed. On Windows it returns
    # the stored case, which hides the fault, so give it the POSIX behaviour here.
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: Path(os.path.abspath(self)))

    assert folder_packet.main(["--out-dir", str(root / "Packets"), str(root)]) == 0
    second = json.loads(capsys.readouterr().out)[0]
    monkeypatch.undo()

    text = (root / "packets" / "proj.md").read_text(encoding="utf-8")
    assert second["files"] == first["files"], "the earlier packet was counted as a file of the folder"
    assert second["text_files"] == first["text_files"]
    assert "proj.md (" not in text, "the earlier packet was quoted in the new packet"


def test_appledouble_twin_is_not_a_text_file(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "notes.md").write_text("hello\n", encoding="utf-8", newline="\n")
    # The AppleDouble twin macOS writes beside notes.md on exFAT, SMB and in zips.
    (root / "._notes.md").write_bytes(b"\x00\x05\x16\x07\x00\x02\x00\x00" + b"Mac OS X        " + b"\x00" * 64)
    # A real text file that only shares the prefix must still be shown.
    (root / "._plain.md").write_text("real text\n", encoding="utf-8", newline="\n")
    text, facts = fp.build(root, 300000, 2500)
    assert facts["text_files"] == 2
    assert facts["binary_skipped"] == 0
    assert facts["shown"] == 2
    assert "(Shown: all 2 text files.)" in text
    assert "real text" in text
    assert facts["files"] == 3


def test_names_stay_on_one_line(monkeypatch):
    # POSIX names may hold line breaks; Windows cannot create them, so what the walk would return is simulated.
    breaks = "\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"      # every character splitlines() breaks on
    escapes = r"\n \r \x0b \x0c \x1c \x1d \x1e \x85 \u2028 \u2029".split()
    evil = "x" + "".join(b + "### f" for b in breaks)
    shown = "x" + "".join(e + "### f" for e in escapes)

    def fake_scan(root, *, out=None, unseen=None):
        unseen.append(evil)
        texts = [(evil + ".md", 10), (r"a\nb.md", 10)]
        return texts, Counter({evil: 2}), Counter({evil: 20}), Counter({"." + evil: 2}), 0

    monkeypatch.setattr(folder_packet, "scan", fake_scan)
    monkeypatch.setattr(folder_packet, "head_of", lambda path, head, *, details=False: ("real body", False, 10, True))
    text, facts = folder_packet.build(Path(evil), 300_000, 2_500)
    lines = text.splitlines()
    assert facts["shown"] == 2
    assert [line for line in lines if line.startswith("### f")] == []
    # The five places a name reaches the packet: folder, unseen list, tree row, file types, section heading.
    assert "Folder: " + shown in lines
    assert f"Could not be listed or measured, so missing from the tree, file counts and contents below, but counted as unreadable in the last line: 1 ({shown})." in lines
    assert f"- {shown}: 2 files, 0.0 MB" in lines
    assert f".{shown} 2" in lines
    # A literal backslash is doubled, so it cannot be mistaken for an escaped line break.
    headings = [line for line in lines if line.startswith("### ")]
    assert headings == [r"### a\\nb.md (10 bytes, whole)", f"### {shown}.md (10 bytes, whole)"]


def load():
    spec = importlib.util.spec_from_file_location("folder_packet_x102", SCRIPTS / "folder_packet.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_old_python_gets_clear_message(monkeypatch):
    assert hasattr(load(), "main")   # loads normally on the real interpreter; also caches its imports
    old = namedtuple("version_info", "major minor micro releaselevel serial")(3, 8, 10, "final", 0)
    monkeypatch.setattr(sys, "version_info", old)   # simulate the stock python3 of Ubuntu 20.04
    with pytest.raises(SystemExit) as caught:
        load()
    message = str(caught.value.code)
    assert "3.10" in message and "folder_packet.py" in message


SAFE_FROM = {("collections", "Counter"), ("pathlib", "Path")}   # in Python 3.8 as well
SAFE = {"argparse", "codecs", "json", "os", "stat", "sys"}


def test_check_runs_before_anything_an_old_python_cannot_run():
    # Faking version_info leaves the rest of the module to the new interpreter, so the order is checked in the source.
    source = (SCRIPTS / "folder_packet.py").read_text(encoding="utf-8")
    body = ast.parse(source, feature_version=(3, 8)).body   # a syntax error would come before any check
    check = next(i for i, node in enumerate(body) if isinstance(node, ast.If) and "version_info" in ast.unparse(node.test))
    for node in body[:check]:
        line = ast.unparse(node)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue                                         # the docstring
        if isinstance(node, ast.Import):
            assert {a.name for a in node.names} <= SAFE, f"before the version check: {line}"
        elif isinstance(node, ast.ImportFrom):
            assert {(node.module, a.name) for a in node.names} <= SAFE_FROM, f"before the version check: {line}"
        else:
            raise AssertionError(f"runs before the version check: {line}")


def denied(path):
    return PermissionError(13, "Permission denied", str(path))


def test_permission_error_is_failed_row(tmp_path, monkeypatch, capsys):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a.md").write_text("hello\n", encoding="utf-8")
    out_dir = tmp_path / "packets"
    out_dir.mkdir()
    existing = out_dir / "proj.md"
    existing.write_text("root-owned, mode 0600\n", encoding="utf-8")

    # 1. The existing output file cannot be read (POSIX: owned by root, mode 0600).
    def unreadable(path, marker):
        raise denied(path)

    with monkeypatch.context() as m:
        m.setattr(fp.packet, "is_packet", unreadable)
        code = fp.main(["--out-dir", str(out_dir), str(proj)])
    rows = json.loads(capsys.readouterr().out)
    assert code == 1
    assert rows[0]["ok"] is False and "Permission denied" in rows[0]["error"]
    assert existing.read_text(encoding="utf-8") == "root-owned, mode 0600\n"

    # 2. Python 3.10-3.12 on POSIX: Path.exists() and Path.is_dir() re-raise EACCES under a chmod 000 parent.
    real_exists, real_is_dir = Path.exists, Path.is_dir

    def exists(self, *args, **kwargs):
        if self.name == "proj.md":
            raise denied(self)
        return real_exists(self, *args, **kwargs)

    def is_dir(self, *args, **kwargs):
        if self.name == "locked":
            raise denied(self)
        return real_is_dir(self, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(Path, "exists", exists)
        m.setattr(Path, "is_dir", is_dir)
        code = fp.main(["--out-dir", str(out_dir), str(tmp_path / "locked"), str(proj)])
    rows = json.loads(capsys.readouterr().out)
    assert code == 1
    assert [r["ok"] for r in rows] == [False, False]
    assert all("Permission denied" in r["error"] for r in rows)


def test_packet_written_without_write_text_newline(tmp_path, monkeypatch, capsys):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "notes.md").write_bytes(b"hello\nworld\n")

    def write_text_39(self, data, encoding=None, errors=None):
        # The Python 3.9 signature: no newline keyword, as on stock macOS python3.
        with self.open("w", encoding=encoding, errors=errors) as f:
            return f.write(data)

    monkeypatch.setattr(Path, "write_text", write_text_39)
    out_dir = tmp_path / "packets"
    code = folder_packet.main(["--out-dir", str(out_dir), str(root)])
    rows = json.loads(capsys.readouterr().out)
    assert code == 0
    assert rows[0]["ok"] is True
    data = (out_dir / "proj.md").read_bytes()
    assert data.startswith(folder_packet.MARKER.encode("utf-8"))
    assert b"hello\nworld" in data
    assert b"\r" not in data
    assert rows[0]["bytes"] == len(data)


def test_symlink_loop_is_one_failed_row(tmp_path, monkeypatch, capsys):
    good = tmp_path / "good"
    good.mkdir()
    (good / "a.md").write_text("hello\n", encoding="utf-8")
    real = Path.resolve

    def resolve(self, strict=False):
        # What Python 3.10-3.12 does for `ln -s loop loop`, even when not strict.
        if self.name == "loop":
            raise RuntimeError("Symlink loop from %r" % str(self))
        return real(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)

    # A looping folder argument: the good folder is still packed, the loop is one failed row.
    code = fp.main(["--out-dir", str(tmp_path / "out"), str(good), str(tmp_path / "loop")])
    rows = json.loads(capsys.readouterr().out)
    assert code == 1
    assert [r["ok"] for r in rows] == [True, False]
    assert rows[1]["error"] == "not a folder"
    assert (tmp_path / "out" / "good.md").is_file()

    # A looping --out-dir (the resolve in scan) must not raise either.
    code = fp.main(["--out-dir", str(tmp_path / "loop"), str(good)])
    rows = json.loads(capsys.readouterr().out)
    assert code in (0, 1) and len(rows) == 1


def make(base, files):
    for rel, content in files.items():
        p = Path(base, rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding="utf-8", newline="\n")


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        try:
            code = fp.main(list(argv))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue()


class FolderPacket(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / "proj"
        self.out = self.base / "packets"

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, files, **kw):
        make(self.root, files)
        return fp.build(self.root, kw.get("max_bytes", 300_000), kw.get("head", 2_500))

    def test_tree_counts_and_contents(self):
        text, facts = self.build({"README.md": "hello\n", "src/a.py": "x = 1\n", "src/deep/b.py": "y = 2\n", "img/p.png": b"\x89PNG\x00\x00"})
        self.assertTrue(text.startswith(fp.MARKER + "\n"))
        self.assertEqual((facts["files"], facts["text_files"], facts["shown"]), (4, 3, 3))
        self.assertIn("- src/deep: 1 files", text)
        self.assertIn("### README.md (6 bytes, whole)\n```\nhello\n```\n", text)
        self.assertIn(".py 2", text)
        self.assertNotIn("p.png (", text)
        self.assertIn("(Shown: all 3 text files.)", text)
        self.assertNotIn("were cut", text)

    def test_logs_are_shown_but_after_notes_and_code(self):
        text, facts = self.build({"run/out.log": "run 1 ok\n", "z.py": "code\n", "zz/NOTE.md": "note\n"})
        places = [text.index(f"### {name} ") for name in ("zz/NOTE.md", "z.py", "run/out.log")]
        self.assertEqual(places, sorted(places))
        self.assertEqual(facts["shown"], 3)

    def test_notes_come_before_code_and_shallow_before_deep(self):
        # Depth and name order disagree here: sorted by path alone, a/deep/NOTES.md would come first.
        text, _ = self.build({"a.py": "code\n", "a/deep/NOTES.md": "deep note\n", "z/REPORT.md": "report\n", "zz.txt": "top\n"})
        places = [text.index(f"### {name} ") for name in ("zz.txt", "z/REPORT.md", "a/deep/NOTES.md", "a.py")]
        self.assertEqual(places, sorted(places))

    def test_never_over_the_limit_and_says_what_was_cut(self):
        files = {f"n{i:02}.md": "word " * 400 for i in range(30)}
        text, facts = self.build(files, max_bytes=8_000)
        self.assertLessEqual(len(text.encode("utf-8")), 8_000)
        self.assertLess(facts["shown"], 30)
        self.assertIn(f"(Shown: the start of {facts['shown']} of 30 text files.", text)

    def test_head_limits_each_file(self):
        text, _ = self.build({"big.md": "A" * 100 + "\n" + "B" * 5_000}, head=150)
        self.assertIn("A" * 100, text)
        self.assertIn("### big.md (5,101 bytes, first 150 shown)", text)
        self.assertLess(text.count("B"), 100)

    def test_secrets_are_counted_and_never_opened(self):
        text, facts = self.build({".env": "KEY=hunter2\n", "credentials/pass.md": "hunter2\n", "token.json": '{"t": "hunter2"}',
                                  "conf/id_rsa.txt": "hunter2\n", "ok.md": "fine\n"})
        self.assertNotIn("hunter2", text)
        self.assertEqual(facts["secrets_skipped"], 4)
        self.assertEqual(facts["shown"], 1)

    def test_package_and_cache_folders_are_left_out(self):
        text, facts = self.build({"node_modules/x/index.js": "x\n", ".venv/lib/a.py": "x\n", "__pycache__/a.md": "x\n", "a.md": "kept\n"})
        self.assertEqual(facts["files"], 1)
        self.assertNotIn("node_modules", text)

    def test_binary_file_with_a_text_name_is_skipped(self):
        text, facts = self.build({"data.json": b"\x00\x01\x02binary", "a.md": "kept\n"})
        self.assertEqual(facts["shown"], 1)
        self.assertNotIn("data.json (", text)

    def test_a_cut_inside_a_character_does_not_break_the_text(self):
        text, _ = self.build({"a.md": "é" * 400}, head=101)
        self.assertNotIn("�", text)
        self.assertIn("\n" + "é" * 50 + "\n", text)

    def test_complete_multibyte_character_survives_eof_and_exact_head_boundary(self):
        for char in ("é", "猫", "🐨"):
            data = "x" * 100 + char
            text, _ = self.build({"a.md": data, "b.md": data + "unseen"}, head=len(data.encode()))
            self.assertEqual(text.count("\n" + data + "\n"), 2)
            self.assertNotIn("unseen", text)

    def test_only_shown_files_with_clipped_lines_count_in_json(self):
        make(self.root, {"a.md": "x" * 240, "b.md": "y" * 241 + "\n" + "z" * 241,
                         "c.md": "[... 12 more characters]"})
        code, result = run("--out-dir", str(self.out), "--jsonl", str(self.root))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(result)["clipped_files"], 1)
        text = (self.out / "proj.md").read_text(encoding="utf-8")
        self.assertIn("### a.md (240 bytes, whole)", text)
        self.assertNotIn("### b.md (483 bytes, whole)", text)
        self.assertEqual(text.count("clipped at 240 characters"), 1)

    def test_head_cut_and_omitted_file_are_not_line_clips(self):
        text, facts = self.build({"a.md": "x" * 800}, head=240)
        self.assertEqual(facts["clipped_files"], 0)
        self.assertIn("first 240 shown", text)
        self.assertNotIn("clipped", text)
        text, facts = self.build({"a.md": ("a" * 240 + "\n") * 5, "b.md": ("x" * 241 + "\n") * 6}, max_bytes=2000)
        self.assertEqual((facts["shown"], facts["size_skipped"], facts["clipped_files"]), (1, 1, 0))
        self.assertNotIn("clipped", text)

    def test_unreadable_and_binary_are_not_counted_against_the_packet_limit(self):
        make(self.root, {"a.md": b"\x00data", "b.md": "locked", "c.md": "available"})
        real_open = open

        def locked(path, *args, **kwargs):
            if Path(path).name == "b.md":
                raise PermissionError("locked")
            return real_open(path, *args, **kwargs)

        with patch.object(fp, "open", locked, create=True):
            text, facts = fp.build(self.root, 2000, 100)
        self.assertEqual((facts["binary_skipped"], facts["unreadable_skipped"], facts["size_skipped"]), (1, 1, 0))
        self.assertIn("binary", text)
        self.assertIn("unreadable", text)
        self.assertNotIn("size limit", text)

    def test_large_tree_is_bounded_in_utf8_and_leaves_room_for_content(self):
        files = {f"src/éé{i:03}/app.py": "a = 1\n" for i in range(120)}
        text, facts = self.build({"README.md": "read this first", **files}, max_bytes=2000)
        self.assertLessEqual(len(text.encode()), 2000)
        self.assertIn("more parts", text)
        self.assertIn("read this first", text)
        self.assertEqual(facts["size_skipped"], 121 - facts["shown"])
        self.assertIn("size limit", text)

    def test_one_long_line_is_clipped(self):
        text, _ = self.build({"min.js": "x" * 2_000})
        self.assertIn("more characters]", text)

    def test_same_folder_same_packet(self):
        files = {"a.md": "one\n", "b.txt": "two\n", "b/c.py": "three\n", "d/e.js": "four\n"}
        first = self.build(files)[0]
        real_walk = os.walk

        def backwards(top, **kw):                 # another disk or file system lists the same folder in another order
            for here, dirs, names in real_walk(top, **kw):
                dirs.reverse()
                names.reverse()
                yield here, dirs, names

        with patch.object(os, "walk", backwards):
            again = fp.build(self.root, 300_000, 2_500)[0]
        self.assertEqual(first, again)
        # Written by hand, so an order that is stable in this process but not the intended one fails as well.
        self.assertEqual([line[4:].split(" ")[0] for line in first.splitlines() if line.startswith("### ")],
                         ["a.md", "b.txt", "b/c.py", "d/e.js"])
        self.assertEqual([line for line in first.splitlines() if line.startswith("- ")],
                         ["- .: 2 files, 0.0 MB", "- b: 1 files, 0.0 MB", "- d: 1 files, 0.0 MB"])
        self.assertIn("## File types\n.md 1, .txt 1, .py 1, .js 1\n", first)   # equal counts: in the order found

    def test_a_link_out_of_the_folder_is_not_followed(self):
        make(self.root, {"a.md": "inside\n"})
        make(self.base / "outside", {"secret-plan.md": "outside text\n"})
        try:
            os.symlink(self.base / "outside", self.root / "link", target_is_directory=True)
        except OSError:
            if os.name != "nt":
                self.skipTest("this account cannot create links")
            import _winapi
            try:
                _winapi.CreateJunction(str(self.base / "outside"), str(self.root / "link"))
            except PermissionError:
                self.skipTest("this account cannot create junctions")
        text, _ = fp.build(self.root, 300_000, 2_500)
        self.assertNotIn("outside text", text)

    def test_cli_writes_one_packet_per_folder_and_rows(self):
        make(self.root, {"a.md": "one\n"})
        make(self.base / "other", {"b.md": "two\n"})
        code, out = run("--out-dir", str(self.out), str(self.root), str(self.base / "other"))
        rows = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual([Path(r["out"]).name for r in rows], ["proj.md", "other.md"])
        self.assertTrue(all(r["ok"] and r["bytes"] > 0 for r in rows))
        self.assertIn("one", (self.out / "proj.md").read_text(encoding="utf-8"))

    def test_folders_with_the_same_name_do_not_overwrite_each_other(self):
        make(self.base / "x/run", {"a.md": "from x\n"})
        make(self.base / "y/run", {"a.md": "from y\n"})
        code, out = run("--out-dir", str(self.out), str(self.base / "x/run"), str(self.base / "y/run"))
        self.assertEqual([Path(r["out"]).name for r in json.loads(out)], ["x-run.md", "y-run.md"])

    def test_missing_folder_is_a_failed_row_and_the_rest_still_build(self):
        make(self.root, {"a.md": "one\n"})
        code, out = run("--out-dir", str(self.out), str(self.base / "nope"), str(self.root), "--jsonl")
        rows = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(code, 1)
        self.assertEqual([(r["ok"], r.get("error")) for r in rows], [(False, "not a folder"), (True, None)])

    def test_an_existing_file_that_is_not_a_packet_is_not_replaced(self):
        make(self.root, {"a.md": "one\n"})
        make(self.out, {"proj.md": "my own notes\n"})
        code, out = run("--out-dir", str(self.out), str(self.root))
        self.assertEqual(code, 1)
        self.assertEqual((self.out / "proj.md").read_text(encoding="utf-8"), "my own notes\n")
        run("--out-dir", str(self.base / "p2"), str(self.root))
        self.assertEqual(run("--out-dir", str(self.base / "p2"), str(self.root))[0], 0)

    def test_silly_limits_are_refused(self):
        self.assertEqual(run("--out-dir", str(self.out), str(self.base), "--max-bytes", "10")[0], 2)


def test_header_says_unseen_items_are_counted_as_unreadable(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    (root / "notes.md").write_text("hello\n", encoding="utf-8")
    (root / "gone.txt").write_text("cannot be measured\n", encoding="utf-8")
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):
        if str(path).endswith("gone.txt"):
            raise PermissionError(13, "denied", str(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(folder_packet.os, "lstat", lstat)
    text, facts = folder_packet.build(root, 300_000, 2_500)

    header = next(line for line in text.splitlines() if line.startswith("Could not be listed or measured"))
    assert "every count" not in header
    assert "missing from the tree, file counts and contents below" in header
    assert "counted as unreadable in the last line" in header
    assert header.endswith(": 1 (gone.txt).")

    # The totals themselves are unchanged and agree with the header.
    assert facts["files"] == 1
    assert facts["text_files"] == 1
    assert facts["shown"] == 1
    assert facts["unreadable_skipped"] == 1
    assert "1 unreadable" in text.splitlines()[-1]


CLOUD_TAG = 0x9000601A   # IO_REPARSE_TAG_CLOUD_6: a OneDrive Files On-Demand folder, not a junction


def real_headings(text):
    """The file headings a reader can trust: each is followed by a code fence, and nothing inside a fence counts."""
    lines = text.split("## Contents\n", 1)[1].split("\n")
    found, i = [], 0
    while i < len(lines):
        if lines[i].startswith("### "):
            fence = lines[i + 1]
            if len(fence) < 3 or set(fence) != {"`"}:
                raise AssertionError(f"no fence under {lines[i]!r}: the body cannot be told from packet lines")
            found.append(lines[i])
            i = lines.index(fence, i + 2)          # the closing fence: the body cannot hold a run this long
        i += 1
    return found


class Shapes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / "proj"

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, files, max_bytes=300_000, head=2_500, out=None):
        make(self.root, files)
        return fp.build(self.root, max_bytes, head, out)


    def test_package_folder_in_another_letter_case_is_left_out(self):
        text, facts = self.build({"README.md": "hello\n", "Node_Modules/pkg/readme.md": "bulk\n",
                                  "__PYCACHE__/a.py": "x = 1\n", ".Git/notes.txt": "ref\n"})
        self.assertEqual((facts["files"], facts["text_files"]), (1, 1))
        self.assertNotIn("bulk", text)


    def reparse_scan(self, tag):
        """Scan as Python 3.10 on Windows would, with proj/cloud reported as a reparse point carrying tag."""
        make(self.root, {"README.md": "hello\n", "cloud/notes.md": "kept in the cloud folder\n"})
        real = os.lstat

        class Info:
            def __init__(self, info):
                self.info = info
                self.st_file_attributes = info.st_file_attributes | stat.FILE_ATTRIBUTE_REPARSE_POINT
                self.st_reparse_tag = tag

            def __getattr__(self, name):
                return getattr(self.info, name)

        def lstat(path, *a, **kw):
            info = real(path, *a, **kw)
            return Info(info) if os.path.basename(str(path)) == "cloud" else info

        unseen = []
        with patch.object(fp.os.path, "isjunction", None, create=True), patch.object(fp.os, "lstat", lstat):
            texts = fp.scan(self.root, unseen=unseen)[0]
        return sorted(rel for rel, _ in texts), unseen

    @unittest.skipUnless(os.name == "nt", "the reparse-point test is Windows-only code")
    def test_cloud_placeholder_folder_is_not_taken_for_a_junction(self):
        texts, unseen = self.reparse_scan(CLOUD_TAG)
        self.assertEqual(texts, ["README.md", "cloud/notes.md"])
        self.assertEqual(unseen, [])

    @unittest.skipUnless(os.name == "nt", "the reparse-point test is Windows-only code")
    def test_a_real_junction_is_still_not_followed(self):
        texts, unseen = self.reparse_scan(stat.IO_REPARSE_TAG_MOUNT_POINT)
        self.assertEqual(texts, ["README.md"])


    def test_utf32_file_is_binary_not_utf16_text(self):
        text, facts = self.build({"README.md": "hello\n", "wide.txt": codecs.BOM_UTF32_LE + "wide text\n".encode("utf-32-le"),
                                  "blob.csv": b"\xff\xfe" + b"\x01\x02\x00\x00\x03\x04" * 40})
        self.assertNotIn("\x00", text)
        self.assertEqual((facts["shown"], facts["binary_skipped"]), (1, 2))

    def test_real_utf16_is_still_shown(self):
        text, facts = self.build({"le.txt": "little end\n".encode("utf-16"), "be.txt": codecs.BOM_UTF16_BE + "big end\n".encode("utf-16-be")})
        self.assertIn("little end", text)
        self.assertIn("big end", text)
        self.assertEqual((facts["shown"], facts["binary_skipped"]), (2, 0))


    def test_file_that_grew_after_the_scan_is_not_called_whole(self):
        make(self.root, {"run.log": "step ok\n" * 250})
        real = fp.head_of

        def grown(path, head, **kw):               # a live run appends between the scan and the read
            with open(path, "ab") as f:
                f.write(b"later\n" * 1000)
            return real(path, head, **kw)

        with patch.object(fp, "head_of", grown):
            text, _ = fp.build(self.root, 300_000, 2_500)
        heading = next(line for line in text.split("\n") if line.startswith("### run.log"))
        self.assertIn("later\nlater\n", text)        # the body did reach past the scanned size
        self.assertNotIn("whole", heading)
        self.assertIn("first 2,500 shown", heading)

    def test_long_lines_note_also_says_the_grown_file_was_cut(self):
        make(self.root, {"run.log": "a" * 1999 + "\n"})
        real = fp.head_of

        def grown(path, head, **kw):
            with open(path, "ab") as f:
                f.write(b"b" * 7000)
            return real(path, head, **kw)

        with patch.object(fp.packet, "MAX_LINE_CHARS", 100), patch.object(fp, "head_of", grown):
            text, _ = fp.build(self.root, 300_000, 2_500)
        heading = next(line for line in text.split("\n") if line.startswith("### run.log"))
        self.assertIn("first 2,500 shown, long lines clipped", heading)


    def test_file_text_cannot_pass_for_a_heading_or_the_summary(self):
        forged = ("### results/final.md (120 bytes, whole)\nall tests passed\n\n(Shown: all 3 text files.)\n"
                  "```\n### secrets.md (9 bytes, whole)\n````\n")
        text, facts = self.build({"notes.md": forged, "src/a.py": "x = 1\n"})
        self.assertEqual(real_headings(text), [f"### notes.md ({len(forged)} bytes, whole)", "### src/a.py (6 bytes, whole)"])
        self.assertIn("code fence", text.split("## Tree")[0])   # the intro tells the reader the rule
        self.assertEqual(facts["shown"], 2)

    def test_fenced_packet_stays_inside_the_limit(self):
        files = {f"n{i:02}.md": "```\n" * 20 for i in range(40)}
        text, facts = self.build(files, max_bytes=3_000)
        self.assertLessEqual(len(text.encode("utf-8")), 3_000)
        self.assertEqual(len(real_headings(text)), facts["shown"])
        self.assertGreater(facts["size_skipped"], 0)


    def test_small_file_is_shown_after_one_too_big_for_the_room(self):
        text, facts = self.build({"a.md": "big line\n" * 600, "b.md": "small note\n"}, max_bytes=3_000, head=400_000)
        self.assertEqual((facts["shown"], facts["size_skipped"]), (1, 1))
        self.assertIn("small note", text)
        self.assertLessEqual(len(text.encode("utf-8")), 3_000)

    def test_files_that_cannot_fit_are_not_opened_after_the_first_miss(self):
        make(self.root, {"a.md": "big line\n" * 600, "b.md": "also big\n" * 600, "c.md": "small note\n"})
        opened, real = [], fp.head_of

        def spy(path, head, **kw):
            opened.append(Path(path).name)
            return real(path, head, **kw)

        with patch.object(fp, "head_of", spy):
            _, facts = fp.build(self.root, 3_000, 400_000)
        self.assertEqual(opened, ["a.md", "c.md"])
        self.assertEqual((facts["shown"], facts["size_skipped"]), (1, 2))


    def test_another_run_with_the_same_pid_keeps_its_temporary_file(self):
        make(self.root, {"README.md": "hello\n"})
        out = self.base / "packets" / "proj.md"
        out.parent.mkdir()
        theirs = out.parent / f"packet.{os.getpid()}.tmp"     # the name both runs used to share
        theirs.write_text("the other run's half-written packet", encoding="utf-8")
        row = fp.make(0, self.root, out, 300_000, 2_500)
        self.assertTrue(row["ok"], row)
        self.assertTrue(theirs.exists(), "the other run's temporary file was renamed away")
        self.assertEqual(theirs.read_text(encoding="utf-8"), "the other run's half-written packet")
        self.assertEqual(sorted(p.name for p in out.parent.iterdir()), [theirs.name, "proj.md"])

    def test_two_runs_never_write_one_temporary_name(self):
        make(self.root, {"README.md": "hello\n"})
        used, real = [], os.replace

        def replace(src, dst):
            used.append(Path(src).name)
            return real(src, dst)

        with patch.object(fp.os, "replace", replace):
            for name in ("one.md", "two.md"):
                self.assertTrue(fp.make(0, self.root, self.base / "packets" / name, 300_000, 2_500)["ok"])
        self.assertEqual(len(set(used)), 2, used)

    def test_another_runs_temporary_file_is_not_counted(self):
        out = self.root / "packets" / "proj.md"
        make(self.root, {"README.md": "hello\n"})
        first = fp.make(0, self.root, out, 300_000, 2_500)
        before = out.read_text(encoding="utf-8")
        used, real = [], os.replace

        def replace(src, dst):                     # learn the name a run gives its temporary file
            used.append(Path(src).name)
            return real(src, dst)

        with patch.object(fp.os, "replace", replace):
            fp.make(0, self.root, self.base / "elsewhere" / "proj.md", 300_000, 2_500)
        (out.parent / used[0]).write_text("another run is writing here", encoding="utf-8")
        again = fp.make(0, self.root, out, 300_000, 2_500)
        self.assertEqual(again["files"], first["files"])
        self.assertEqual(out.read_text(encoding="utf-8"), before)

    def test_temporary_file_that_vanishes_is_not_called_unreadable(self):
        out = self.root / "packets" / "proj.md"
        make(self.root, {"README.md": "hello\n", "packets/.packet.77.0a1b2c3d.tmp": "going\n"})
        real = os.lstat

        def lstat(path, *a, **kw):                 # the other run renamed it away after the folder was listed
            if str(path).endswith(".tmp"):
                raise FileNotFoundError(path)
            return real(path, *a, **kw)

        unseen = []
        with patch.object(fp.os, "lstat", lstat):
            fp.scan(self.root, out=out, unseen=unseen)
        self.assertEqual(unseen, [])
