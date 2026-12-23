"""Review slice prefetch-code-lane-44: one test or more for each fault fixed in lane.py. All behavioural: each calls
the real function or command and looks at what the caller gets. Offline; the only process started is count.py."""


import ctypes
import errno
import json
import os
from pathlib import Path
import signal
import sys
import time
import types

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
sys.path.insert(0, str(SCRIPTS))
import lane  # noqa: E402


def made_lane(tmp_path, root=None, rows=("3\t1\t0\ta.txt",)):
    """A lane written by hand, open and not held, so nothing is counted and no holder is asked."""
    root = root or tmp_path / "root"
    home = tmp_path / "lane"
    (home / "count-open").mkdir(parents=True)
    (home / "count-open" / "files.tsv").write_text("".join(r + "\n" for r in rows), encoding="utf-8")
    (home / "LANE.json").write_text(json.dumps({"root": str(root), "state": "open", "held": False, "opened": "then"}),
                                    encoding="utf-8")
    return root, home


def run(capsys, *argv):
    code = lane.main([str(a) for a in argv])
    return code, json.loads(capsys.readouterr().out)


# ---- C512 ---------------------------------------------------------------------------------------------------------

def test_c512_another_writer_taking_the_old_shared_temp_name_does_not_break_this_write(tmp_path, monkeypatch):
    real = os.replace

    def replace(src, dst):
        # The other process's replace lands first: it moves away the temp file every writer used to share.
        (tmp_path / "LANE.json.tmp").unlink(missing_ok=True)
        return real(src, dst)
    monkeypatch.setattr(lane.os, "replace", replace)
    lane.write_lane(tmp_path, {"root": "r", "state": "open"})
    assert json.loads((tmp_path / "LANE.json").read_text(encoding="utf-8"))["state"] == "open"


def test_c512_a_failed_write_leaves_no_temp_file(tmp_path, monkeypatch):
    def replace(src, dst):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(lane.os, "replace", replace)
    with pytest.raises(OSError):
        lane.write_lane(tmp_path, {"root": "r"})
    assert [p.name for p in tmp_path.iterdir()] == []


# ---- C515 ---------------------------------------------------------------------------------------------------------

def test_c515_a_rewrite_cut_short_leaves_the_snapshot_whole(tmp_path, monkeypatch):
    rows = "1\t1\t0\tkeep.txt\n1\t1\t0\tlane/LANE.json\n"
    (tmp_path / "files.tsv").write_text(rows, encoding="utf-8", newline="\n")

    def cut(file, mode="r", *args, **kw):
        fh = open(file, mode, *args, **kw)
        if "w" in mode:                               # the disk fills just after the file was emptied
            fh.close()
            raise OSError(28, "No space left on device")
        return fh
    monkeypatch.setattr(lane, "open", cut, raising=False)
    with pytest.raises(OSError):
        lane.drop_lane_rows(tmp_path, "lane")
    assert (tmp_path / "files.tsv").read_bytes() == rows.encode()
    assert [p.name for p in tmp_path.iterdir()] == ["files.tsv"]


def test_c515_the_lane_rows_still_go(tmp_path):
    (tmp_path / "files.tsv").write_text("1\t1\t0\tkeep.txt\n1\t1\t0\tlane/LANE.json\n", encoding="utf-8", newline="\n")
    lane.drop_lane_rows(tmp_path, "lane")
    assert (tmp_path / "files.tsv").read_bytes() == b"1\t1\t0\tkeep.txt\n"
    assert [p.name for p in tmp_path.iterdir()] == ["files.tsv"]


# ---- C519, C520 ---------------------------------------------------------------------------------------------------

class Keep:
    """A started `holder.py keep`, in the shape start_holder uses."""
    pid = 4242

    def __init__(self, codes):
        self.codes, self.returncode = list(codes), None

    def poll(self):
        if len(self.codes) > 1:
            self.returncode = self.codes.pop(0)
        else:
            self.returncode = self.codes[0]
        return self.returncode


@pytest.fixture
def holder(tmp_path, monkeypatch):
    """start_holder with no process started: Popen gives a Keep, and stop_tree only records what it was given."""
    (tmp_path / "index").mkdir()
    seen = types.SimpleNamespace(stopped=[], keep=None, lane=tmp_path)

    def popen(cmd, **kw):
        return seen.keep
    monkeypatch.setattr(lane.subprocess, "Popen", popen)
    monkeypatch.setattr(lane, "stop_tree", lambda proc: seen.stopped.append(proc) or [])
    return seen


def test_c519_ctrl_c_just_after_the_holder_starts_still_stops_it(holder, monkeypatch):
    holder.keep = Keep([None])

    def interrupted():
        raise KeyboardInterrupt
    monkeypatch.setattr(lane, "time", types.SimpleNamespace(monotonic=interrupted, sleep=lambda s: None))
    with pytest.raises(KeyboardInterrupt):
        lane.start_holder("root", holder.lane, "model", 60)
    assert holder.stopped == [holder.keep], "the detached holder was left running, named nowhere"


def test_c519_ctrl_c_while_the_holder_is_being_started_still_stops_it(holder, monkeypatch):
    holder.keep = Keep([None])

    def popen(cmd, **kw):
        signal.raise_signal(signal.SIGINT)            # the process is made, and its handle not yet given back
        for _ in range(100):                          # the interpreter has every chance to raise it here
            pass
        return holder.keep
    monkeypatch.setattr(lane.subprocess, "Popen", popen)
    with pytest.raises(KeyboardInterrupt):
        lane.start_holder("root", holder.lane, "model", 60)
    assert holder.stopped == [holder.keep], "the detached holder was left running, named nowhere"
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler


def test_c520_a_note_left_by_a_holder_that_has_ended_is_not_success(holder):
    holder.keep = Keep([3])                           # keep failed at its start, and wrote the note on its way out
    lane.live_note(holder.lane).write_text(json.dumps({"pid": 1}), encoding="utf-8")
    proc, why = lane.start_holder("root", holder.lane, "model", 60)
    assert proc is None and "code 3" in why
    assert holder.stopped == [holder.keep]


def test_c520_a_note_cut_short_is_not_success(holder, monkeypatch):
    holder.keep = Keep([None, None, 3])
    lane.live_note(holder.lane).write_text('{"pid": 1, "po', encoding="utf-8")
    monkeypatch.setattr(lane, "time", types.SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda s: None))
    proc, why = lane.start_holder("root", holder.lane, "model", 60)
    assert proc is None and "code 3" in why


def test_c520_a_whole_note_from_a_running_holder_is_success(holder):
    holder.keep = Keep([None])
    lane.live_note(holder.lane).write_text(json.dumps({"pid": 1}), encoding="utf-8")
    assert lane.start_holder("root", holder.lane, "model", 60) == (holder.keep, None)
    assert holder.stopped == []


# ---- C521, C523 ---------------------------------------------------------------------------------------------------

@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_text("one\n", encoding="utf-8")
    return root


def test_c521_a_count_log_that_cannot_be_written_is_a_json_error(tree, monkeypatch, capsys):
    real = Path.write_text

    def write(self, *args, **kw):
        if self.name == "count.log":
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *args, **kw)
    monkeypatch.setattr(Path, "write_text", write)
    code, out = run(capsys, "open", tree, tree / "lane")
    assert code == lane.EXIT_FAILED and "count.log" in out["error"]
    assert not (tree / "lane" / "LANE.json").exists()


def test_c521_an_index_log_that_cannot_be_opened_is_a_json_error(tree, tmp_path, monkeypatch, capsys):
    def held(file, *args, **kw):
        if Path(file).name == "index.log":
            raise PermissionError(13, "Permission denied", str(file))
        return open(file, *args, **kw)
    monkeypatch.setattr(lane, "open", held, raising=False)
    monkeypatch.setattr(lane, "missing", lambda model: ([], "model"))
    monkeypatch.setattr(lane, "mean_suffix", lambda model: None)
    code, out = run(capsys, "open", tree, tmp_path / "lane")
    assert code == lane.EXIT_FAILED and "index.log" in out["error"]
    assert not (tmp_path / "lane" / "LANE.json").exists()


def test_c523_nothing_is_read_again_between_committing_the_lane_and_reporting_it(tree, monkeypatch, capsys):
    real, calls = lane.load_snapshot, []

    def once(folder):
        calls.append(folder)
        if len(calls) > 1:                            # count-open locked or touched since the first read
            raise PermissionError(13, "Permission denied", str(folder))
        return real(folder)
    monkeypatch.setattr(lane, "load_snapshot", once)
    code, out = run(capsys, "open", tree, tree / "lane")
    assert (code, out["state"], out["files_at_open"]) == (lane.EXIT_OK, "open", 1)
    assert len(calls) == 1


# ---- C524 ---------------------------------------------------------------------------------------------------------

def test_c524_changed_refuses_a_root_that_is_gone(tmp_path, capsys):
    root, home = made_lane(tmp_path)                  # the root was never made: unplugged, renamed or offline
    code, out = run(capsys, "changed", home, "--no-refresh")
    assert code == lane.EXIT_FAILED and str(root) in out["error"]
    assert "deleted" not in out and "counts" not in out


def test_c524_close_of_a_root_that_is_gone_still_closes_and_lists_nothing_as_deleted(tmp_path, capsys):
    root, home = made_lane(tmp_path)                  # close is what stops the holder, so it is not refused
    code, out = run(capsys, "close", home)
    assert code == lane.EXIT_FAILED and str(root) in out["error"]
    assert (out["state"], out["counts"]) == ("closed", None)
    page = (home / "CLOSE.md").read_text(encoding="utf-8")
    assert "Not compared" in page and "a.txt" not in page and "## Deleted" not in page
    assert json.loads((home / "LANE.json").read_text(encoding="utf-8"))["state"] == "closed"


def unlistable(monkeypatch, name):
    """Every folder of this name refuses to be listed, as one another login owns or a share that went offline does."""
    real = os.scandir

    def scandir(path="."):
        if os.path.basename(os.path.normpath(path)) == name:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)
    monkeypatch.setattr(lane.count.os, "scandir", scandir)


def test_c524_changed_refuses_when_a_folder_of_the_snapshot_cannot_be_listed(tmp_path, monkeypatch, capsys):
    root, home = made_lane(tmp_path, rows=("3\t1\t0\ta.txt", "3\t1\t0\tsub/b.txt"))
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "b.txt").write_text("two", encoding="utf-8")
    (root / "a.txt").write_text("one", encoding="utf-8")
    unlistable(monkeypatch, "sub")
    code, out = run(capsys, "changed", home, "--no-refresh")
    assert code == lane.EXIT_FAILED and "cannot be read" in out["error"]
    assert "deleted" not in out and "counts" not in out
    code, out = run(capsys, "close", home)
    assert code == lane.EXIT_FAILED and out["counts"] is None
    assert "b.txt" not in (home / "CLOSE.md").read_text(encoding="utf-8")


def test_c524_changed_refuses_a_root_that_is_there_but_cannot_be_listed(tmp_path, monkeypatch, capsys):
    root, home = made_lane(tmp_path)                  # an unplugged drive can leave its mount folder behind
    root.mkdir()
    unlistable(monkeypatch, "root")
    code, out = run(capsys, "changed", home, "--no-refresh")
    assert code == lane.EXIT_FAILED and str(root) in out["error"]
    assert "deleted" not in out


def test_c524_a_folder_that_hides_no_file_of_the_snapshot_does_not_stop_the_lists(tmp_path, monkeypatch, capsys):
    root, home = made_lane(tmp_path)                  # unreadable at open too: the snapshot has nothing of it
    (root / "sub").mkdir(parents=True)
    (root / "a.txt").write_text("one!", encoding="utf-8")
    unlistable(monkeypatch, "sub")
    code, out = run(capsys, "changed", home, "--no-refresh")
    assert (code, out["changed"], out["deleted"]) == (lane.EXIT_OK, ["a.txt"], [])


def test_c524_a_deleted_file_is_listed_when_the_folder_that_cannot_be_read_is_another_one(tmp_path, monkeypatch, capsys):
    root, home = made_lane(tmp_path)                  # a.txt is gone, and sub never held a file of the snapshot
    (root / "sub").mkdir(parents=True)
    unlistable(monkeypatch, "sub")
    code, out = run(capsys, "changed", home, "--no-refresh")
    assert (code, out.get("deleted")) == (lane.EXIT_OK, ["a.txt"])


def test_c524_a_root_that_is_there_still_lists_what_was_deleted(tmp_path, capsys):
    root, home = made_lane(tmp_path)
    root.mkdir()
    code, out = run(capsys, "changed", home, "--no-refresh")
    assert (code, out["deleted"]) == (lane.EXIT_OK, ["a.txt"])


# ---- C525 to C528 -------------------------------------------------------------------------------------------------

def test_a_findings_row_whose_quote_holds_a_lone_cr_is_one_row(tmp_path):
    f = tmp_path / "f.tsv"
    f.write_bytes(b"a.txt\t1\tone\rtwo\r\nb.txt\t2\tq\r\n")
    assert [(r[0], r[1]) for r in lane.read_findings(f)] == [("a.txt", 1), ("b.txt", 2)]


def test_a_count_file_held_open_for_a_moment_does_not_end_the_open(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("only Windows refuses to replace a file another program holds")
    (tmp_path / "files.tsv").write_text("3\t1\t0\ta.txt\n3\t1\t0\tlane/x\n", encoding="utf-8")
    real, calls = os.replace, []

    def replace(src, dst):
        calls.append(dst)
        if len(calls) == 1:
            raise PermissionError(13, "Access is denied")
        return real(src, dst)
    monkeypatch.setattr(lane.os, "replace", replace)
    lane.drop_lane_rows(tmp_path, "lane")
    assert "a.txt" in (tmp_path / "files.tsv").read_text(encoding="utf-8") and len(calls) == 2


def test_c525_dot_and_empty_parts_of_a_path_are_dropped_and_dot_dot_is_kept(tmp_path):
    f = tmp_path / "f.tsv"
    f.write_text("./src/a.py\t1\tq\nsrc//a.py\t1\tq\nsrc/a.py/\t1\tq\n.\\src\\a.py\t1\tq\n../a.py\t1\tq\n/src/a.py\t1\tq\n", encoding="utf-8")
    assert [r[0] for r in lane.read_findings(f)] == ["src/a.py"] * 4 + ["../a.py", "/src/a.py"]


def test_c525_a_true_quote_under_a_dotted_path_is_confirmed(tmp_path, capsys):
    root, home = made_lane(tmp_path)
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "f.tsv").write_text("./src/a.py\t1\tx = 1\n../a.py\t1\tx = 1\n", encoding="utf-8")
    code, out = run(capsys, "check", home, tmp_path / "f.tsv", "--out", tmp_path / "out.tsv")
    assert [(r["path"], r["verdict"]) for r in out["results"]] == [("src/a.py", "CONFIRMED"), ("../a.py", "NOT CONFIRMED")]
    assert out["results"][1]["note"].startswith("refused")


def test_c525_compare_reads_the_path_the_same_way(tmp_path):
    f = tmp_path / "f.tsv"
    f.write_text("./src/a.py\t1\tq\n", encoding="utf-8")
    assert list(lane.read_rows(f)) == [("src/a.py", 1)]


def test_c526_a_lone_cr_does_not_end_a_line(tmp_path):
    (tmp_path / "log.txt").write_bytes(b"10%\r20%\r30%\r40%\r50%\r60%\rdone: 7 files\r\nnext\n")
    got, why = lane.disk_lines(tmp_path, "log.txt", [1])
    assert why is None and sorted(got) == [1, 2]
    assert got[1].endswith("done: 7 files") and got[2] == "next"
    out = lane.confirm_on_disk(tmp_path, "log.txt", 1, "done: 7 files")
    assert (out["confirmed"], out["on_that_exact_line"]) == (True, True)


def test_c527_a_file_that_is_there_but_fails_to_read_is_not_called_missing(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    errors = [OSError(5, "Input/output error"), FileNotFoundError(2, "No such file or directory")]

    def failing(file, *args, **kw):
        raise errors.pop(0)
    monkeypatch.setattr(lane, "open", failing, raising=False)
    assert lane.disk_lines(tmp_path, "a.txt", [1]) == (None, "the file cannot be read: Input/output error")
    assert lane.disk_lines(tmp_path, "a.txt", [1]) == (None, "the file is not on disk")


def test_c528_a_line_field_that_is_not_a_whole_number_names_its_row(tmp_path):
    f = tmp_path / "f.tsv"
    for field in ("12-14", "L12", "12.0"):
        f.write_text(f"a.py\t1\tq\na.py\t{field}\tq\n", encoding="utf-8")
        with pytest.raises(ValueError) as failure:
            lane.read_findings(f)
        assert "row 2" in str(failure.value) and repr(field) in str(failure.value)


def test_c527_a_path_the_system_refuses_as_a_name_is_not_called_a_file_that_is_there(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("one\n", encoding="utf-8")
    errors = [OSError(errno.ENAMETOOLONG, "File name too long"), OSError(errno.EINVAL, "Invalid argument"),
              IsADirectoryError(errno.EISDIR, "Is a directory")]

    def failing(file, *args, **kw):
        raise errors.pop(0)
    monkeypatch.setattr(lane, "open", failing, raising=False)
    assert lane.disk_lines(tmp_path, "a.txt", [1]) == (None, "the path cannot be read")
    assert lane.disk_lines(tmp_path, "a.txt", [1]) == (None, "the path cannot be read")
    assert lane.disk_lines(tmp_path, "a.txt", [1]) == (None, "the file is not on disk")


def test_c528_compare_names_the_row_too(tmp_path):
    f = tmp_path / "f.tsv"
    f.write_text("a.py\t1\tq\n\na.py\t12-14\tq\n", encoding="utf-8")
    with pytest.raises(ValueError) as failure:
        lane.read_rows(f)
    assert "row 3" in str(failure.value) and "'12-14'" in str(failure.value)


# ---- C517 ---------------------------------------------------------------------------------------------------------

class ReusedId:
    """keep (10) started a child (20) that ends before it can be opened. Before that child, id 20 was a stranger's, and
    the stranger left its own child (30). Process 40 is a true child of 20. A handle here is the process id."""

    def __init__(self, now):
        second = 10_000_000
        self.born = {10: now - 9 * second, 30: now - 6 * second, 40: now - 2 * second}
        self.child_20_born = now - 3 * second
        self.rows, self.i, self.ended = [(20, 10), (30, 20), (40, 20)], 0, []

    def CreateToolhelp32Snapshot(self, *_):
        return 99

    def Process32FirstW(self, _, ref):
        self.i = 0
        return self.Process32NextW(_, ref)

    def Process32NextW(self, _, ref):
        if self.i == len(self.rows):
            return 0
        ref._obj.pid, ref._obj.parent = self.rows[self.i]
        self.i += 1
        return 1

    def OpenProcess(self, _access, _inherit, pid):
        if pid in self.born:
            return pid
        ctypes.set_last_error(87)
        return None

    def TerminateProcess(self, handle, _):
        self.ended.append(handle)

    def WaitForSingleObject(self, handle, _):
        return 0 if handle in self.ended else 258

    def CloseHandle(self, _):
        return 1


@pytest.mark.skipif(os.name != "nt", reason="the Windows way to end a process tree")
def test_c517_a_strangers_child_older_than_the_ended_process_that_took_its_parents_id_is_not_ended(monkeypatch):
    class Record(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("pid", ctypes.c_ulong), ("parent", ctypes.c_ulong)]
    k = ReusedId(lane.file_time(time.time_ns()))
    monkeypatch.setattr(lane, "windows_kernel", lambda: (k, Record))
    monkeypatch.setattr(lane, "started_at", lambda kernel, handle: k.born[handle])
    monkeypatch.setattr(lane, "start_times", lambda: {10: k.born[10], 20: k.child_20_born, 30: k.born[30], 40: k.born[40]})
    left = lane.stop_tree_windows(types.SimpleNamespace(pid=10))
    assert 30 not in k.ended, "an unrelated process was ended"
    assert (sorted(set(k.ended)), left) == ([10, 40], [])


@pytest.mark.skipif(os.name != "nt", reason="the Windows way to end a process tree")
def test_c517_without_the_start_time_the_true_children_of_an_ended_process_are_still_ended(monkeypatch):
    class Record(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("pid", ctypes.c_ulong), ("parent", ctypes.c_ulong)]
    k = ReusedId(lane.file_time(time.time_ns()))
    monkeypatch.setattr(lane, "windows_kernel", lambda: (k, Record))
    monkeypatch.setattr(lane, "started_at", lambda kernel, handle: k.born[handle])
    monkeypatch.setattr(lane, "start_times", lambda: {})
    assert lane.stop_tree_windows(types.SimpleNamespace(pid=10)) == [] and 40 in k.ended


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
