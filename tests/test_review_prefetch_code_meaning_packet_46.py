"""Review items C538 to C553 in meaning_packet.py. Every test here is behavioural: it calls the script's own code.
Nothing starts a model: the model parts are patched out, or the run is keywords only."""
import unittest

import direct_run

import json
import os
from pathlib import Path
import stat
import subprocess
import sys

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import meaning_packet as mp


def project(tmp_path):
    """A one-file project, a reports folder with one report, and where the packets go."""
    root, reports, out = tmp_path / "proj", tmp_path / "reports", tmp_path / "out"
    root.mkdir()
    reports.mkdir()
    (root / "app.py").write_text("def retry_limit():\n    return 3\n", encoding="utf-8")
    (reports / "r.md").write_text("the retry_limit is wrong\n", encoding="utf-8")
    return root, reports, out


def test_c538_import_and_keywords_run_without_a_home_folder(tmp_path):
    root, reports, out = project(tmp_path)
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in {"HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", mp.MODEL_ENV, mp.MODEL_PLACES_ENV}}
    # Where the password database could still name a home, the fault needs a user without an entry: not built here.
    check = subprocess.run([sys.executable, "-c", "from pathlib import Path\ntry:\n    Path.home()\nexcept RuntimeError:\n    print('none')"],
                           env=env, capture_output=True, text=True, timeout=60)
    if check.stdout.strip() != "none":
        raise unittest.SkipTest("this system still finds a home folder without the variables")
    got = subprocess.run([sys.executable, str(SCRIPTS / "meaning_packet.py"), "--keywords-only", "--root", str(root),
                          "--reports-dir", str(reports), "--out-dir", str(out)], env=env, capture_output=True, text=True, timeout=100)
    print("PROOF_REACHED", flush=True)
    assert got.returncode == 0, got.stderr[-400:]
    assert json.loads(got.stdout)[0]["ok"] is True
    # With no model named and no home there is no default model: asked for, it is lacking, not a traceback.
    code = "import json, meaning_packet as mp; print(json.dumps([mp.default_models(), mp.model_dir()[1], [str(p) for p in mp.MODEL_PLACES]]))"
    got = subprocess.run([sys.executable, "-c", code], env=env, cwd=str(SCRIPTS), capture_output=True, text=True, timeout=100)
    assert got.returncode == 0, got.stderr[-400:]
    assert json.loads(got.stdout) == [[[None, "cls"]], None, []]


def test_c539_file_grown_after_the_scan_is_not_read(tmp_path, monkeypatch):
    (tmp_path / "small.py").write_text("keep = 1\n", encoding="utf-8")
    (tmp_path / "grown.py").write_bytes(b"x = 1\n" * (mp.MAX_FILE_BYTES // 6 + 10))
    # The scan saw grown.py while it was still small.
    monkeypatch.setattr(mp.folder_packet, "scan", lambda root: ([("grown.py", 10), ("small.py", 9)],))
    seen = {c[0] for c in mp.chunks(tmp_path)}
    print("PROOF_REACHED", flush=True)
    assert seen == {"small.py"}


def test_c539_file_swapped_for_a_link_after_the_scan_is_not_read(tmp_path, monkeypatch):
    root, outside = tmp_path / "proj", tmp_path / "outside.py"
    root.mkdir()
    outside.write_text("private = 'outside the root'\n", encoding="utf-8")
    (root / "small.py").write_text("keep = 1\n", encoding="utf-8")
    try:
        os.symlink(outside, root / "swapped.py")
    except OSError:
        # Windows without the right to make links: a plain file that lstat calls a link stands in for one.
        (root / "swapped.py").write_text("private = 'outside the root'\n", encoding="utf-8")
        real = os.lstat

        def lstat(path, *args, **kwargs):
            st = real(path, *args, **kwargs)
            if Path(path).name != "swapped.py":
                return st
            return os.stat_result((stat.S_IFLNK | 0o777,) + tuple(st)[1:])

        monkeypatch.setattr(mp.os, "lstat", lstat)
    # The scan saw swapped.py while it was still a plain file.
    monkeypatch.setattr(mp.folder_packet, "scan", lambda root: ([("small.py", 9), ("swapped.py", 30)],))
    got = mp.chunks(root)
    print("PROOF_REACHED", flush=True)
    assert {c[0] for c in got} == {"small.py"}
    assert not any("outside the root" in c[3] for c in got)


def holder(folder):
    """An Embedder with only what identity() reads: no runtime and no model is loaded."""
    e = object.__new__(mp.Embedder)
    e.pool, e.device, e.batch, e.runtime, e.folder, e.onnx = "cls", "cpu", 4, "test", folder, folder / "model.onnx"
    return e


def model_folder(tmp_path):
    (tmp_path / "model.onnx").write_bytes(b"weights")
    (tmp_path / "tokenizer.json").write_text("{}", encoding="utf-8")
    return tmp_path


def test_c542_file_that_vanishes_before_it_is_opened_does_not_crash_identity(tmp_path, monkeypatch):
    folder = model_folder(tmp_path)
    before = holder(folder).identity()
    stray = folder / "stray.json"
    stray.write_text("{}", encoding="utf-8")

    def opened(path, *args, **kwargs):
        if Path(path) == stray:               # another run removes it between is_file() and open()
            stray.unlink()
        return open(path, *args, **kwargs)

    monkeypatch.setattr(mp, "open", opened, raising=False)
    print("PROOF_REACHED", flush=True)
    assert holder(folder).identity() == before


def test_c542_temporary_file_of_another_run_does_not_change_identity(tmp_path):
    folder = model_folder(tmp_path)
    before = holder(folder).identity()
    (folder / "prefetch-device.1234.tmp").write_text("half written", encoding="utf-8")
    print("PROOF_REACHED", flush=True)
    assert holder(folder).identity() == before


def interrupted_write(tmp_path, monkeypatch, at):
    """Write both packets over an earlier pair, with Ctrl-C just after replacement number `at` (1 is the wide packet)."""
    first = tmp_path / "out" / "r.md"
    wide = first.parent / "wide" / "r.md"
    wide.parent.mkdir(parents=True)
    first.write_text(mp.MARKER + "\nOLD MAIN\n", encoding="utf-8", newline="\n")
    wide.write_text(mp.MARKER + "\nOLD WIDE\n", encoding="utf-8", newline="\n")
    real, calls = mp.replace_file, []

    def replace_then_interrupt(tmp, path):
        real(tmp, path)
        calls.append(path)
        if len(calls) == at:
            raise KeyboardInterrupt

    monkeypatch.setattr(mp, "replace_file", replace_then_interrupt)
    try:
        mp.write_packets(first, "the report", [("app.py", 1, 1, "x = 1")], 1, 3000, 6000)
    except KeyboardInterrupt:
        pass
    else:
        raise AssertionError("the interrupt did not leave write_packets")
    return first.read_text(encoding="utf-8"), wide.read_text(encoding="utf-8")


def test_c546_interrupt_after_the_wide_packet_is_replaced_puts_the_old_one_back(tmp_path, monkeypatch):
    main, wide = interrupted_write(tmp_path, monkeypatch, 1)
    print("PROOF_REACHED", flush=True)
    assert ("OLD MAIN" in main, "OLD WIDE" in wide) == (True, True)


def test_c546_interrupt_after_the_main_packet_is_replaced_puts_both_old_ones_back(tmp_path, monkeypatch):
    main, wide = interrupted_write(tmp_path, monkeypatch, 2)
    print("PROOF_REACHED", flush=True)
    assert ("OLD MAIN" in main, "OLD WIDE" in wide) == (True, True)


def test_c550_folder_named_like_a_report_is_not_a_report(tmp_path, capsys):
    root, reports, out = project(tmp_path)
    (reports / "notes.md").mkdir()
    code = mp.main(["--keywords-only", "--root", str(root), "--reports-dir", str(reports), "--out-dir", str(out)])
    rows = json.loads(capsys.readouterr().out)
    print("PROOF_REACHED", flush=True)
    assert [r["report"] for r in rows] == ["r.md"]
    assert code == 0


def refused(argv, capsys):
    """The message main refuses these arguments with, or an empty string when it runs them."""
    try:
        mp.main(argv)
    except SystemExit as exc:
        return f"{exc.code} {capsys.readouterr().err}"
    capsys.readouterr()
    return ""


def test_c551_empty_model_dir_is_refused(tmp_path, monkeypatch, capsys):
    root, reports, out = project(tmp_path)
    monkeypatch.delenv(mp.MODEL_ENV, raising=False)
    monkeypatch.setattr(mp, "missing_parts", lambda given=None: ["numpy"])     # whatever is installed, no model starts here
    for given in ("", "@mean", "  "):
        got = refused(["--model-dir", given, "--root", str(root), "--reports-dir", str(reports), "--out-dir", str(out)], capsys)
        print("PROOF_REACHED", flush=True)
        assert got.startswith("2 ") and "--model-dir is empty" in got, (given, got)
    assert refused(["--probe", "--model-dir", ""], capsys).startswith("2 ")


def test_c553_note_says_keywords_only_when_every_model_fails_to_load(tmp_path, monkeypatch, capsys):
    root, reports, out = project(tmp_path)
    monkeypatch.setattr(mp, "missing_parts", lambda given=None: [])            # every part is there

    def broken(given, pool, fresh=False):
        raise RuntimeError("the runtime does not load")

    monkeypatch.setattr(mp, "fastest", broken)
    code = mp.main(["--model-dir", str(tmp_path / "model"), "--root", str(root), "--reports-dir", str(reports), "--out-dir", str(out)])
    row = json.loads(capsys.readouterr().out)[0]
    print("PROOF_REACHED", flush=True)
    assert (code, row["method"]) == (0, "keywords")
    assert row["note"] == "keywords only; a model did not load: RuntimeError"


def test_c553_note_is_unchanged_while_another_model_still_ranks(tmp_path, monkeypatch, capsys):
    root, reports, out = project(tmp_path)
    monkeypatch.setattr(mp, "missing_parts", lambda given=None: [])

    class Vector:
        def __matmul__(self, other):
            return 1.0

    class Loaded:
        fell_back, device = False, "cpu"

        def __init__(self, given, device, batch, pool):
            if given.endswith("bad"):
                raise RuntimeError("this one does not load")

        def embed(self, texts):
            return [Vector() for _ in texts]

    monkeypatch.setattr(mp, "Embedder", Loaded)
    code = mp.main(["--device", "cpu", "--model-dir", str(tmp_path / "bad"), "--model-dir", str(tmp_path / "good"),
                    "--root", str(root), "--reports-dir", str(reports), "--out-dir", str(out)])
    row = json.loads(capsys.readouterr().out)[0]
    assert (code, row["method"], row["note"]) == (0, "keywords+meaning", "a model did not load on cpu: RuntimeError")


load_tests = direct_run.loader(globals())

if __name__ == "__main__":
    unittest.main()
