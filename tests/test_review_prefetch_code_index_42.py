"""Review items C496 to C505 in index.py: each test fails on the code as it was before its fix.

All of them are behavioural and run the real build or status with a fake card; none starts a model.
test_empty_root_keeps_every_vector is a characterization test for C499, which was left as it is.
"""


import json
import os
import signal
import sys
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "datasets-frontier-prefetch" / "scripts"))

import index  # noqa: E402


class FakeGpu:
    device = "fake"
    chunks = 0
    load_error = None
    made = 0

    def __init__(self, *args, **kwargs):
        type(self).made += 1
        if self.load_error:
            raise self.load_error
        self.seconds = {"tokenise": 0.0, "card": 0.0}

    def embed(self, bodies):
        return [[0.0] for _ in bodies]


class FakeSaver:
    remove_error = None
    in_add = None             # called inside add, where Ctrl-C is held back
    closed = 0

    def __init__(self, *args, **kwargs):
        self.done = {}
        self.known = set()
        self.seconds = 0.0
        self.manifest = {"files": 0, "vectors": 0, "shards": []}

    def remove_files(self, names):
        if self.remove_error:
            raise self.remove_error

    def add(self, hashes, vecs, bodies):
        if self.in_add:
            type(self).in_add()
        self.known.update(hashes)

    def add_file(self, record):
        self.manifest["files"] += 1

    def close(self):
        type(self).closed += 1


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """A root with one file, an index folder, and a build with a fake card and a fake saver."""
    root, out = tmp_path / "root", tmp_path / "out"
    root.mkdir()
    out.mkdir()
    source = root / "a.py"
    source.write_bytes(b"x = 1\n")

    class Gpu(FakeGpu):
        pass

    class Saver(FakeSaver):
        pass

    def scan(folder, unseen=None):
        if Gpu.scan_error:
            raise Gpu.scan_error
        return ([("a.py", source.stat().st_size)],)

    Gpu.scan_error = None
    monkeypatch.setattr(index.mp.folder_packet, "scan", scan)
    monkeypatch.setattr(index.count, "bind_root", lambda folder, *args: Path(folder))
    monkeypatch.setattr(index.gpu, "Gpu", Gpu)
    monkeypatch.setattr(index.save, "Saver", Saver)
    monkeypatch.setattr(index, "file_chunks", lambda text: [(0, 1, "x = 1", "hash1")])
    return types.SimpleNamespace(root=root, out=out, Gpu=Gpu, Saver=Saver, patch=monkeypatch)


def args(tree, **more):
    given = dict(root=str(tree.root), index=str(tree.out), model="fake", max_tokens=256, token_budget=4096,
                 readers=1, meter=0, seconds=0)
    return types.SimpleNamespace(**{**given, **more})


def run_main(tree, *options):
    tree.patch.setattr(sys, "argv", ["index.py", "build", str(tree.root), str(tree.out), "--model", "fake", "--meter", "0", *options])
    try:
        index.main()
    except SystemExit as exc:
        return exc.code
    return 0


def stop_made(tree, started, seconds_before):
    stop = tree.out / "STOP"
    stop.write_bytes(b"")
    made = started - int(seconds_before * 1e9)
    os.utime(stop, ns=(made, made))
    return stop


def test_stop_whose_time_was_rounded_down_still_stops_this_build(tree, capsys):
    """C496: FAT and exFAT keep 2-second times, so a STOP made while the modules load can read as older than the start."""
    started = time.time_ns() // 2_000_000_000 * 2_000_000_000 + 1_500_000_000
    stop = stop_made(tree, started, 1.5)             # so its time is a whole 2 seconds, as such a disk keeps it
    index.build(args(tree, started=started))
    got = capsys.readouterr()
    print("PROOF_REACHED", flush=True)
    assert "stopped by the STOP file" in got.out
    assert "removed a STOP file" not in got.err
    assert not stop.exists()


def test_stop_from_well_before_the_start_is_still_removed(tree, capsys):
    """The other side of C496: the allowance must not make an old STOP stop a fresh build."""
    started = time.time_ns()
    stop = stop_made(tree, started, 30)
    index.build(args(tree, started=started))
    got = capsys.readouterr()
    assert "removed a STOP file made before this build started" in got.err
    assert "finished" in got.out and not stop.exists()


def test_old_stop_that_cannot_be_removed_does_not_crash_the_build(tree, capsys):
    """C497: a STOP that is a folder (or read-only, or open elsewhere on Windows) cannot be unlinked."""
    (tree.out / "STOP").mkdir()
    code = run_main(tree)
    got = capsys.readouterr()
    print("PROOF_REACHED", flush=True)
    assert code == 0, got.err
    assert "usage:" not in got.err
    assert "could not remove" in got.err and "STOP" in got.err
    assert "stopped by the STOP file" in got.out
    assert tree.Saver.closed == 1


@pytest.mark.parametrize("fault", ["remove_error", "load_error", "scan_error"])
def test_saver_is_closed_when_the_build_fails_before_the_main_loop(tree, capsys, fault):
    """C500: the scan, loading the model and removing old records ran outside any try, so the saver stayed open."""
    tree.patch.setattr(tree.Gpu if fault != "remove_error" else tree.Saver, fault, OSError("disk gone"))
    code = run_main(tree)
    err = capsys.readouterr().err
    print("PROOF_REACHED", flush=True)
    assert "disk gone" in err
    assert code == (1 if fault == "remove_error" else 2)      # which report it gets is unchanged
    assert tree.Saver.closed == 1


def test_refused_build_closes_the_saver_once(tree, capsys):
    """The unseen path closed the saver by hand; under the new try it must still be closed exactly once."""
    tree.patch.setattr(index.mp.folder_packet, "scan", lambda folder, unseen=None: (unseen.append("locked"), [])[1:])
    assert run_main(tree) == index.UNSEEN_EXIT
    assert "build refused" in capsys.readouterr().err
    assert tree.Saver.closed == 1


def test_held_ctrl_c_is_delivered_when_the_handler_is_the_default(tree, capsys):
    """C501: with SIG_DFL in force, a Ctrl-C that arrived while a batch was saved was dropped without a word."""
    raised = []
    tree.patch.setattr(index.signal, "raise_signal", raised.append)      # the real one would end the test run
    tree.patch.setattr(tree.Saver, "in_add", lambda: signal.getsignal(signal.SIGINT)(signal.SIGINT, None))
    old = signal.signal(signal.SIGINT, signal.SIG_DFL)
    try:
        index.build(args(tree))
        after = signal.getsignal(signal.SIGINT)
    finally:
        signal.signal(signal.SIGINT, old)
    print("PROOF_REACHED", flush=True)
    assert raised == [signal.SIGINT]
    assert after == signal.SIG_DFL                # put back before the signal is delivered


def test_held_ctrl_c_stays_dropped_when_it_is_ignored(tree, capsys):
    """SIG_IGN means the caller wants no Ctrl-C at all: nothing is raised for it."""
    raised = []
    tree.patch.setattr(index.signal, "raise_signal", raised.append)
    tree.patch.setattr(tree.Saver, "in_add", lambda: signal.getsignal(signal.SIGINT)(signal.SIGINT, None))
    old = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        index.build(args(tree))
    finally:
        signal.signal(signal.SIGINT, old)
    assert raised == []
    assert "finished" in capsys.readouterr().out


def test_status_counts_a_file_that_vanished_as_nothing(tmp_path, monkeypatch, capsys):
    """C504: a build renames its .tmp files; one listed and then gone before stat() ended status with an error."""
    manifest = {"files": 2, "vectors": 3, "shards": [1], "model": "m", "max_tokens": 256}
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "vectors-00001.npy").write_bytes(b"x" * 200_000)
    going = tmp_path / "vectors-00002.npy.tmp"
    going.write_bytes(b"y" * 100_000)
    is_file = Path.is_file

    def renamed_after_the_look(self):
        found = is_file(self)
        if found and self.name == going.name:
            os.unlink(self)                       # the build renamed it between is_file() and stat()
        return found

    monkeypatch.setattr(Path, "is_file", renamed_after_the_look)
    monkeypatch.setattr(sys, "argv", ["index.py", "status", str(tmp_path)])
    code = 0
    try:
        index.main()
    except SystemExit as exc:
        code = exc.code
    got = capsys.readouterr()
    print("PROOF_REACHED", flush=True)
    assert code == 0, got.err
    assert not going.exists()                     # the race did happen
    shown = json.loads(got.out)
    assert shown["vectors"] == 3 and shown["index_mb"] == 0.2


@pytest.mark.parametrize("options", [("--token-budget", "-1"), ("--max-tokens", "0"), ("--max-tokens", "-5"),
                                     ("--seconds", "-1"), ("--meter", "-1")])
def test_limits_below_their_range_are_refused_before_the_build(tree, capsys, options):
    """C505: only --readers was checked, so a negative limit went into the build."""
    code = run_main(tree, *options)
    err = capsys.readouterr().err
    print("PROOF_REACHED", flush=True)
    assert code == 2
    assert "usage:" in err and options[0] in err
    assert tree.Gpu.made == 0 and tree.Saver.closed == 0      # nothing was opened


@pytest.mark.parametrize("options", [("--seconds", "0"), ("--meter", "0"), ("--max-tokens", "1"), ("--token-budget", "0"),
                                     ("--token-budget", "128")])
def test_limits_at_the_edge_of_their_range_still_build(tree, capsys, options):
    """A budget under the token limit worked before (one text in a call) and still does."""
    assert run_main(tree, *options) == 0
    assert "finished" in capsys.readouterr().out


def test_empty_root_keeps_every_vector(tmp_path, monkeypatch, capsys):
    """C499, characterization: a root that lists as empty drops the file records, not the vectors, so nothing is
    embedded again when the files are back. This shows what the build does today; it is not a regression test."""
    np = pytest.importorskip("numpy")
    root, away, out = tmp_path / "root", tmp_path / "away", tmp_path / "out"
    root.mkdir()
    (root / "a.py").write_text("def f(x):\n    return x + 1\n", encoding="utf-8")
    embedded = []

    class Gpu(FakeGpu):
        def embed(self, bodies):
            embedded.extend(bodies)
            return np.zeros((len(bodies), 4), dtype=np.float32)

    monkeypatch.setattr(index.gpu, "Gpu", Gpu)
    given = dict(root=str(root), index=str(out), model="fake", max_tokens=256, token_budget=4096, readers=1, meter=0, seconds=0)
    index.build(types.SimpleNamespace(**given))
    first = len(embedded)
    assert first > 0
    root.rename(away)
    root.mkdir()                                  # the bare mount point: it lists, and it is empty
    index.build(types.SimpleNamespace(**given))
    empty = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    root.rmdir()
    away.rename(root)
    index.build(types.SimpleNamespace(**given))
    back = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert empty["files"] == 0 and empty["vectors"] == first      # records gone, vectors kept
    assert back["files"] == 1 and len(embedded) == first          # read again, embedded never again


if __name__ == "__main__":        # it uses pytest's own marks or fixtures
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
