"""Lane : hold a big run's folder open, and close it with one short page.

The chat that conducts a run opens a lane when it decides to, before the run. The agents inside the run never use
it. A second chat, on another login on the same computer, can enter the lane to confirm findings and compare.

  lane.py open ROOT LANE [--model DIR] [--every 60] [--reserve] [--gpu-idle 30] [--note "what the run is"]
  lane.py changed LANE [--no-refresh]
  lane.py check LANE FINDINGS [--out FILE]
  lane.py compare FILE_A FILE_B
  lane.py close LANE [--page FILE]
  lane.py status LANE

open     counts ROOT into LANE/count-open (how things were; nothing is opened), builds the index in LANE/index and
         starts `holder.py keep` on it, detached, then writes LANE/LANE.json. While it waits for the holder the state
           is "opening"; an open cut short there leaves that state, and close ends it. Without the model or its packages the
         lane is still opened, by the count alone ("held": false). A holder that is not live in time is stopped with
         every process it started; "why_not_held" says so, or names the processes it could not confirm stopped.
         A model value ending in @mean is refused: the holder supports cls pooling only.
changed  every file added, changed (size or time) and deleted since open, of any kind. LANE is left out.
check    FINDINGS has one finding a line: path, line, quoted words, separated by tabs. Each is confirmed through the
         holder when it is live (the call `bridge.py confirm` makes), else from the file on disk. A line starting
         with # is a comment, unless it is a row for a file whose name starts with # (no space after the #).
compare  two check outputs, or two findings files: which rows agree, which differ, which only one has.
close    runs changed, writes the closing page (default LANE/CLOSE.md), stops the holder, sets the state "closed".
         Close never deletes or moves anything in ROOT.
status   opening, open or closed, held or not, since when, and the holder's own status when it is live.

Examples:
  python lane.py open "C:/work/project" "C:/lanes/run-12" --note "fix the parser, 40 agents"
  python lane.py changed "C:/lanes/run-12"
  python lane.py check "C:/lanes/run-12" findings.tsv --out checked-b.tsv
  python lane.py compare checked-a.tsv checked-b.tsv
  python lane.py close "C:/lanes/run-12"
On Linux and macOS the command is python3 and the folders are written the POSIX way:
  python3 lane.py open ~/work/project ~/lanes/run-12 --note "fix the parser, 40 agents"
  python3 lane.py close ~/lanes/run-12

Every command prints one JSON object. Exit codes: 0 done; 2 bad usage; 3 the lane is in the wrong state (open on an
open lane, close on a closed one); 4 not a lane; 5 check: at least one finding not confirmed; 6 compare: the two
differ; 7 a step failed. Standard library only: the other scripts are started as processes.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
import errno
import http.client
import io
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import count  # noqa: E402
EXIT_OK, EXIT_USAGE, EXIT_STATE, EXIT_NO_LANE, EXIT_NOT_CONFIRMED, EXIT_DIFFER, EXIT_FAILED = 0, 2, 3, 4, 5, 6, 7
PAGE_LIST = 200          # each list on the closing page is cut here, with a count of the rest
LIVE_WAIT = 300          # seconds open waits for the holder's LIVE.json
STOP_WAIT = 60           # seconds close waits for LIVE.json to go
KILL_WAIT = 10           # seconds a failed open waits for the processes it ends to be gone
ASK_AT_ONCE = 4          # findings check puts to the holder at one time; its listen queue takes five
FIRST_LINE = 300         # characters of a verdict's first line the closing page shows
MARGIN = 3               # lines either side a quote may sit on, as the holder's confirm allows
LINE_MAX = 64 * 1024 * 1024    # characters of one line the disk check holds in memory; a longer one is refused,
                               # and all of a verdict's first line that close reads


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def say(obj, code=EXIT_OK):
    print(json.dumps(obj, indent=1, ensure_ascii=False))
    return code


def child_env():
    return {**os.environ, "PYTHONUTF8": "1"}


# ---- the lane's own notes -----------------------------------------------------------------------------------------

def read_note(path, encoding):
    """The text of a note. Windows can refuse it for a moment while another process replaces or deletes it, so a
    refusal is tried again for about a second, as write_lane does."""
    for n in range(20):
        try:
            return path.read_text(encoding=encoding)
        except PermissionError:
            if n == 19:
                raise
            time.sleep(0.05)


def read_lane(lane):
    """LANE.json as a dict, or None when there is none. ValueError when it is there but cannot be used."""
    p = Path(lane) / "LANE.json"
    if not p.is_file():
        return None
    try:
        info = json.loads(read_note(p, "utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"not a lane: LANE.json in {lane} cannot be read: {exc}") from exc
    if not isinstance(info, dict) or not isinstance(info.get("root"), str):
        raise ValueError(f"not a lane: LANE.json in {lane} is not an object with a root")
    return info


def write_lane(lane, info):
    p = Path(lane) / "LANE.json"
    tmp = p.with_name(f"LANE.json.{os.getpid()}.tmp")    # its own: a close and a second chat can write at one time
    try:
        tmp.write_text(json.dumps(info, indent=1, ensure_ascii=False), encoding="utf-8")
        for n in range(20):
            try:
                return os.replace(tmp, p)
            except PermissionError:                   # Windows, while another chat reads it: tried for about a second
                if n == 19:
                    raise
                time.sleep(0.05)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


@contextlib.contextmanager
def opening(lane):
    """True while this command alone may open LANE, False when another open has it. The system drops the lock when
    the process ends, however it ends, so a crash leaves nothing to clear."""
    with open(Path(lane) / "open.lock", "a+b") as fh:
        mine = True
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            mine = False
        except OSError:                               # a drive without locks: open as before
            pass
        yield mine


def live_note(lane):
    return Path(lane) / "index" / "LIVE.json"


def read_live(lane):
    """LIVE.json as a dict, or None when it is not there. ValueError when it cannot be read as one."""
    try:
        live = json.loads(read_note(live_note(lane), "utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ValueError(f"LIVE.json cannot be read: {exc}") from exc
    if not isinstance(live, dict):
        raise ValueError("LIVE.json is not an object")
    return live


def ask_holder(lane, path, payload):
    """The bridge's own call, made in this process. None when the holder is not live or refused."""
    if not live_note(lane).is_file():
        return None
    sys.path.insert(0, str(HERE))
    import bridge                                     # standard library only, like this file
    try:
        with contextlib.redirect_stdout(io.StringIO()):     # the bridge prints its own notes; this command prints one object
            return bridge.call(str(Path(lane) / "index"), path, payload)
    except (SystemExit, OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return None                                   # the last five: a damaged LIVE.json, or an answer cut short


# ---- counting -----------------------------------------------------------------------------------------------------

def same_folder(a, b):
    """True when two paths name one folder, however each is typed. False when either is not there."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def disk_name(folder, name):
    """`name` as the disk spells it in `folder`: a volume that ignores case takes it typed in any case."""
    try:
        names = os.listdir(folder)
    except OSError:
        return name
    if name in names or not os.path.lexists(folder / name):
        return name
    return next((n for n in names if same_folder(folder / n, folder / name)), name)


def lane_prefix(root, lane):
    """LANE's path relative to ROOT with forward slashes, or None when it is outside ROOT. ROOT is found by what it
    is, not by how it is typed, and each name below it is taken as the disk has it, as the walk gives it."""
    root, lane = Path(root).resolve(), Path(lane).resolve()
    up = next((p for p in (lane, *lane.parents) if p == root or same_folder(p, root)), None)
    if up is None:
        return None
    at = root
    for part in lane.relative_to(up).parts:
        at = at / disk_name(at, part)
    rel = at.relative_to(root).as_posix()
    return rel if rel != "." else ""


def in_lane(rel, prefix):
    if prefix is None:
        return False
    a, b = (rel.lower(), prefix.lower()) if os.name == "nt" else (rel, prefix)
    return b == "" or a == b or a.startswith(b + "/")


class Walked(dict):
    """What walk found, and the folders and entries it could not read: their files are in neither."""
    unread = frozenset()


def walk(root):
    """Match the opening snapshot exactly, including link and junction exclusions."""
    sys.path.insert(0, str(HERE))
    import count
    unread = set()
    found = Walked((rel, (size, modified)) for rel, size, modified, _ in count.walk(root, unread=unread))
    found.unread = unread
    return found


def load_snapshot(lane):
    files = {}
    for line in (Path(lane) / "count-open" / "files.tsv").read_text(encoding="utf-8").splitlines():
        parts = line.split("\t", 3)
        if len(parts) == 4:
            files[count.decode_path(parts[3])] = (int(parts[0]), int(parts[1]))
    return files


def drop_lane_rows(folder, prefix):
    """count.py counts the whole root; when LANE sits inside it, take LANE's own files back out."""
    if prefix is None:
        return
    for name in ("files.tsv", "hashes.tsv"):
        p = Path(folder) / name
        if p.is_file():
            keep = [line for line in p.read_text(encoding="utf-8").splitlines(True)
                    if not in_lane(count.decode_path(line.rstrip("\n").split("\t", 3)[-1]), prefix)]
            tmp = p.with_name(f"{name}.{os.getpid()}.tmp")    # replaced whole, as write_lane does: a cut one reads as files added
            try:
                with open(tmp, "w", encoding="utf-8", newline="\n") as fh:    # Path.write_text takes newline only from Python 3.10
                    fh.write("".join(keep))
                count.replace_file(tmp, p)
            except BaseException:
                with contextlib.suppress(OSError):
                    tmp.unlink(missing_ok=True)
                raise


# ---- open ---------------------------------------------------------------------------------------------------------

def missing(model):
    """What the holder lacks on this machine (meaning_packet.missing_parts), and the model folder it would use."""
    sys.path.insert(0, str(HERE))
    import meaning_packet as mp                       # its import needs nothing outside the standard library
    return mp.missing_parts(model), str(mp.model_dir(model)[0])


def mean_suffix(model):
    """The raw model value open would use (--model, else meaning_packet's variable) when it ends with @mean, else None."""
    sys.path.insert(0, str(HERE))
    import meaning_packet as mp
    raw = model or os.environ.get(mp.MODEL_ENV) or ""
    return raw if raw.endswith("@mean") else None


def windows_kernel():
    """kernel32 with the calls stop_tree needs, and the record its process list is read into."""
    import ctypes
    from ctypes import wintypes as w

    class Entry(ctypes.Structure):                    # PROCESSENTRY32W
        _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD), ("heap", ctypes.c_size_t), ("module", w.DWORD),
                    ("threads", w.DWORD), ("parent", w.DWORD), ("priority", w.LONG), ("flags", w.DWORD), ("exe", w.WCHAR * 260)]
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, result, args in (("CreateToolhelp32Snapshot", w.HANDLE, [w.DWORD, w.DWORD]),
                               ("Process32FirstW", w.BOOL, [w.HANDLE, ctypes.POINTER(Entry)]),
                               ("Process32NextW", w.BOOL, [w.HANDLE, ctypes.POINTER(Entry)]),
                               ("OpenProcess", w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]),
                               ("GetProcessTimes", w.BOOL, [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4),
                               ("TerminateProcess", w.BOOL, [w.HANDLE, w.UINT]),
                               ("WaitForSingleObject", w.DWORD, [w.HANDLE, w.DWORD]),
                               ("CloseHandle", w.BOOL, [w.HANDLE])):
        call = getattr(k, name)
        call.restype, call.argtypes = result, args
    return k, Entry


def started_at(k, handle):
    """When a process started, as a Windows file time (100 ns steps since 1601), or None."""
    import ctypes
    from ctypes import wintypes as w
    t = [w.FILETIME() for _ in range(4)]
    ok = k.GetProcessTimes(handle, *(ctypes.byref(x) for x in t))
    return (t[0].dwHighDateTime << 32) + t[0].dwLowDateTime if ok else None


def start_times():
    """{process id: when it started, as started_at gives it} of every process, read without opening any: Windows refuses
    to open some, such as another login's. {} when Windows does not give the list."""
    import ctypes
    from ctypes import wintypes as w

    class Info(ctypes.Structure):                     # the first part of SYSTEM_PROCESS_INFORMATION
        _fields_ = [("next", ctypes.c_uint32), ("threads", ctypes.c_uint32), ("skipped", ctypes.c_int64 * 3),
                    ("created", ctypes.c_int64), ("used", ctypes.c_int64 * 2), ("name_size", ctypes.c_uint32),
                    ("name", ctypes.c_void_p), ("priority", ctypes.c_int32), ("pid", ctypes.c_size_t)]
    query = ctypes.WinDLL("ntdll").NtQuerySystemInformation
    query.restype, query.argtypes = w.LONG, [w.ULONG, ctypes.c_void_p, w.ULONG, ctypes.POINTER(w.ULONG)]
    size = 1 << 19
    for _ in range(5):                                # the list can grow between two calls
        buf, needed = ctypes.create_string_buffer(size), w.ULONG()
        status = query(5, buf, size, ctypes.byref(needed))    # SystemProcessInformation
        if status == 0:
            break
        if status & 0xFFFFFFFF != 0xC0000004:         # STATUS_INFO_LENGTH_MISMATCH: the buffer is too small
            return {}
        size = max(size * 2, needed.value + 65536)
    else:
        return {}
    at, times = 0, {}
    while True:
        info = Info.from_buffer(buf, at)
        times[info.pid] = info.created
        if not info.next:
            return times
        at += info.next


def file_time(unix_ns):
    return unix_ns // 100 + 116_444_736_000_000_000


def stop_tree_windows(proc):
    """Windows keeps no process groups to end, so follow the parent ids. The list is read before anything is ended,
    because a venv's python.exe is a launcher that takes its own child with it and so cuts the chain. It is read again
    until a pass finds nothing new and nothing alive. Every process found is held open, so its id cannot be reused. One
    that had already ended cannot be held: only what started before that was seen can be its child."""
    import ctypes
    from time import time_ns
    k, Entry = windows_kernel()

    def born(handle):
        return started_at(k, handle)

    def parents():
        """[(process id, parent id)] of every process, or None when Windows does not give the list."""
        snap = k.CreateToolhelp32Snapshot(2, 0)       # TH32CS_SNAPPROCESS
        if snap in (None, ctypes.c_void_p(-1).value):
            return None
        try:
            e, rows = Entry(size=ctypes.sizeof(Entry)), []
            more = k.Process32FirstW(snap, ctypes.byref(e))
            while more:
                rows.append((e.pid, e.parent))
                more = k.Process32NextW(snap, ctypes.byref(e))
            return rows or None
        finally:
            k.CloseHandle(snap)

    def grab(pid):
        return k.OpenProcess(0x00101001, False, pid)  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION | TERMINATE

    def alive():
        return [pid for pid, (handle, _) in tree.items() if handle and k.WaitForSingleObject(handle, 0) != 0]
    tree, refused = {}, set()                         # process id: (handle, when it started)
    ended = {}                                        # process id: when it was found already ended
    end = time.monotonic() + KILL_WAIT
    try:
        handle = grab(proc.pid)                       # proc still holds the process, so this id is the right one
        tree[proc.pid] = (handle, born(handle) if handle else None)
        if tree[proc.pid][1] is None:                 # without its start time, a reused id could pass for its child
            proc.kill()
            return [proc.pid]
        while True:
            left, times, rows, new = alive(), start_times(), parents(), False      # the times first: an id in both is no newer than its row
            refused.clear()                           # one that was only on its way out is gone by the next pass
            again = rows is not None
            while again:                              # children of children, in whatever order the list gives them
                again = False
                for pid, parent in rows:
                    if parent not in tree or pid in tree or pid in refused:
                        continue
                    handle = grab(pid)
                    if not handle:
                        if ctypes.get_last_error() != 87:      # 87: it has already ended
                            started = start_times().get(pid)
                            if started is None or tree[parent][1] <= started <= ended.get(parent, started):
                                refused.add(pid)      # else a reused id, as below
                            continue
                        started = times.get(pid)      # its own start, where known: a stranger's child left under this id is older
                        if started is None or not tree[parent][1] <= started <= ended.get(parent, started):
                            started = tree[parent][1]
                        tree[pid], again = (None, started), True
                        ended[pid] = file_time(time_ns())
                        continue
                    started = born(handle)
                    if started is None or not tree[parent][1] <= started <= ended.get(parent, started):
                        # older than its parent, or younger than its parent's end: a reused id, not ours
                        k.CloseHandle(handle)
                        if started is None:
                            refused.add(pid)
                        continue
                    tree[pid], again, new = (handle, started), True, True
            if rows is not None and not new and not left and not refused:
                return []
            if time.monotonic() >= end:
                return sorted({*alive(), *refused}) or [proc.pid]
            for pid in alive():
                k.TerminateProcess(tree[pid][0], 1)
            time.sleep(0.05)
    finally:
        for handle, _ in tree.values():
            if handle:
                k.CloseHandle(handle)


PROC = "/proc"           # Linux lists its processes here; where there is none (macOS), nothing below changes


def proc_stat(pid):
    """(state, process group) of a process as Linux's /proc gives them, or None when it cannot be read."""
    try:
        with open(os.path.join(PROC, str(pid), "stat"), encoding="utf-8", errors="replace") as fh:
            rest = fh.read().rsplit(")", 1)[1].split()    # the name before the ) may hold spaces and brackets
        return rest[0], int(rest[2])
    except (OSError, IndexError, ValueError):
        return None


def only_zombies(group):
    """True when every process still in this group has ended and only waits to be collected. A container whose
    first process collects nothing keeps them for good, and a signal to the group goes on succeeding."""
    try:
        names = os.listdir(PROC)
    except OSError:
        return False
    found = [s for s in (proc_stat(n) for n in names if n.isdecimal()) if s and s[1] == group]
    return bool(found) and all(state == "Z" for state, _ in found)


def stop_tree(proc):
    """End `holder.py keep` and everything it started: the holder itself is keep's child, and outlives it otherwise.
    Returns the process ids not confirmed gone, so [] means that all of them have ended."""
    if os.name == "nt":
        left = stop_tree_windows(proc)
        proc.poll()
        return left
    end = time.monotonic() + KILL_WAIT
    while True:
        try:
            os.killpg(proc.pid, signal.SIGKILL)       # keep leads its own session, so this is its group and no other
        except ProcessLookupError:
            return []
        except PermissionError:                       # macOS says this of a group whose last members are ending
            pass
        proc.poll()                                   # collect keep, or its group never empties
        if only_zombies(proc.pid):                    # all ended; nothing on this machine collects them
            return []
        if time.monotonic() >= end:
            return [proc.pid]
        time.sleep(0.05)


def drop_dead_note(lane, all_gone=False):
    """Remove the LIVE.json a stopped holder wrote on its way out: it would refuse the next open. One whose process
    still runs stays. all_gone: stop_tree confirmed the whole tree ended, so a note cut short goes too."""
    try:
        try:
            pid = json.loads(live_note(lane).read_text(encoding="utf-8")).get("pid")
        except (ValueError, AttributeError):          # not JSON, or not an object: it names no process
            pid = None
        if type(pid) is not int or pid <= 0:
            if all_gone:
                live_note(lane).unlink(missing_ok=True)
            return
        if os.name == "nt":
            gone = wait_for_keeper(pid)
        else:
            try:
                os.kill(pid, 0)
                gone = (proc_stat(pid) or ("",))[0] == "Z"    # ended, and only waits to be collected
            except ProcessLookupError:
                gone = True
        if gone:
            live_note(lane).unlink(missing_ok=True)
    except (OSError, ValueError, AttributeError):
        return


def start_holder(root, lane, model, every, reserve=False, gpu_idle=30, named=None):
    """Start `holder.py keep` detached, so it outlives this command. Returns (process, None) once LIVE.json is
    there, or (None, why). named: called with the process before the wait, to record it."""
    log = open(Path(lane) / "holder.log", "a", encoding="utf-8")
    cmd = [sys.executable, "-u", "-B", str(HERE / "holder.py"), "keep", str(root), str(Path(lane) / "index"),
           "--model", model, "--count", str(Path(lane) / "count-open"), "--every", str(every)]
    cmd.extend(["--gpu-idle", str(gpu_idle)])
    if reserve:
        cmd.append("--reserve")
    kw = {"stdin": subprocess.DEVNULL, "stdout": log, "stderr": subprocess.STDOUT, "env": child_env(), "close_fds": True}
    proc = None
    try:                                              # from before the start: Ctrl+C does not reach the detached holder
        pressed, old = [], signal.getsignal(signal.SIGINT)
        try:
            # Ctrl+C waits until the process has a name here: one raised inside Popen would leave it running, unnamed.
            if old not in (None, signal.SIG_IGN):     # None: a handler Python did not set, and could not put back
                with contextlib.suppress(ValueError):     # not the main thread: Ctrl+C does not come here
                    signal.signal(signal.SIGINT, lambda *_: pressed.append(1))
            if os.name == "nt":
                flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
                try:
                    proc = subprocess.Popen(cmd, creationflags=flags | 0x01000000, **kw)     # CREATE_BREAKAWAY_FROM_JOB
                except OSError:
                    proc = subprocess.Popen(cmd, creationflags=flags, **kw)           # the job does not allow breakaway
            else:
                proc = subprocess.Popen(cmd, start_new_session=True, **kw)
        finally:
            log.close()
            if old is not None:
                with contextlib.suppress(ValueError):
                    signal.signal(signal.SIGINT, old)
        if pressed:
            raise KeyboardInterrupt
        end = time.monotonic() + LIVE_WAIT
        if named:
            named(proc)
        while True:
            late = time.monotonic() >= end            # read before the look, so a holder live at the last moment is kept
            gone = proc.poll() is not None            # before the note: a holder that fails writes one on its way out
            if not gone and live_note(lane).is_file():
                with contextlib.suppress(ValueError):     # a note cut short is not there yet
                    if read_live(lane) is not None:
                        return proc, None
            if gone or late:
                break
            time.sleep(0.5)
    except BaseException:                             # Ctrl+C: no LANE.json will name this holder, so nothing would stop it
        if proc:
            left = stop_tree(proc)
            drop_dead_note(lane, left == [])
        raise
    code = proc.returncode
    left = stop_tree(proc)
    drop_dead_note(lane, left == [])
    unsure = f"the holder is not confirmed stopped, check process {', '.join(map(str, left))}" if left else ""
    if code is not None:
        return None, f"holder.py keep ended with code {code}; " + (f"{unsure}; " if left else "") + "see holder.log in the lane"
    return None, f"no LIVE.json after {LIVE_WAIT} s; {unsure or 'the holder was stopped'}; see holder.log in the lane"


def put_back(lane, old):
    """Leave LANE.json as it was before a failed open: the closed lane's own, or none."""
    with contextlib.suppress(OSError):
        if old:
            write_lane(lane, old)
        else:
            (Path(lane) / "LANE.json").unlink(missing_ok=True)


def cmd_open(a):
    root, lane = Path(a.root), Path(a.lane)
    if not root.is_dir():
        return say({"error": f"ROOT is not a folder: {root}"}, EXIT_USAGE)
    if root.resolve() == lane.resolve() or same_folder(root, lane) or a.every < 0 or a.gpu_idle < 0:
        return say({"error": "use separate folders and non-negative intervals"}, EXIT_USAGE)
    raw = mean_suffix(a.model) if lane_prefix(root, lane) is None else None
    if raw:                                           # only when the holder would be given this model
        return say({"error": f"the model value ends with the @mean suffix: {raw}. The holder supports cls pooling only; "
                             "give --model or PREFETCH_MODEL_DIR a folder without @mean"}, EXIT_USAGE)
    with contextlib.ExitStack() as stack:
        try:                                          # only the folder and its lock: open_lane reports its own failures
            lane.mkdir(parents=True, exist_ok=True)
            mine = stack.enter_context(opening(lane))
        except OSError as exc:
            return say({"error": f"the lane could not be opened for writing: {exc}; it may belong to another login",
                        "lane": str(lane)}, EXIT_FAILED)
        if not mine:
            return say({"error": "another open or close of this lane is still running", "lane": str(lane)}, EXIT_STATE)
        return open_lane(a, root, lane)


def open_lane(a, root, lane):
    try:
        old = read_lane(lane)
    except ValueError as exc:
        return say({"error": str(exc)}, EXIT_NO_LANE)
    if old and old.get("state") == "open":
        return say({"error": f"this lane is already open (since {old.get('opened')}); close it first", "lane": str(lane)}, EXIT_STATE)
    if old and old.get("state") == "opening":         # this command has the lock, so the open that wrote it is gone
        return say({"error": f"an earlier open of this lane was cut short (since {old.get('opened')}); close it first",
                    "lane": str(lane)}, EXIT_STATE)
    if live_note(lane).exists():
        return say({"error": "holder notice already exists. Check its status before opening this lane."}, EXIT_STATE)
    if old and Path(old["root"]).resolve() != root.resolve() and not same_folder(old["root"], root):
        return say({"error": "lane belongs to another root. Use a new lane."}, EXIT_STATE)
    prefix = lane_prefix(root, lane)
    t = time.perf_counter()
    r = subprocess.run([sys.executable, "-B", str(HERE / "count.py"), "build", str(root), str(lane / "count-open"), "--seconds", "60"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=child_env(), stdin=subprocess.DEVNULL)
    try:
        (lane / "count.log").write_text(r.stdout + r.stderr, encoding="utf-8")
    except OSError as exc:                            # a full disk, or a log another program holds
        return say({"error": f"count.log could not be written: {exc}"}, EXIT_FAILED)
    if r.returncode != 0 or not (lane / "count-open" / "files.tsv").is_file():
        return say({"error": f"count.py build failed with code {r.returncode}; see count.log in the lane"}, EXIT_FAILED)
    drop_lane_rows(lane / "count-open", prefix)
    sys.path.insert(0, str(HERE))
    import packet                                     # the size note; standard library only
    snap = load_snapshot(lane)                        # read once, before LANE.json: nothing may fail between that and the answer
    counted, size_note = len(snap), packet.size_note(sum(s for s, _ in snap.values()), len(snap))
    info = {"root": str(root.resolve()), "lane": str(lane.resolve()), "opened": now(), "note": a.note or "", "state": "open",
            "held": False, "why_not_held": None, "holder_pid": None, "model": None, "every": a.every, "files_at_open": counted,
            "count_seconds": round(time.perf_counter() - t, 1), "closed": None}
    proc = None
    if prefix is not None:
        info["why_not_held"] = "count only. Put the lane outside the root for a held index."
    else:
        lacking, model = missing(a.model)
        info["model"] = model
        if lacking:
            info["why_not_held"] = "missing: " + "; ".join(lacking) + ". The count and the closing page work without the holder."
        else:
            try:
                log = open(lane / "index.log", "w", encoding="utf-8")
            except OSError as exc:
                return say({"error": f"index.log could not be written: {exc}"}, EXIT_FAILED)
            with log:
                b = subprocess.run([sys.executable, "-B", str(HERE / "index.py"), "build", str(root), str(lane / "index"), "--model", model],
                                   stdout=log, stderr=subprocess.STDOUT, env=child_env(), stdin=subprocess.DEVNULL)
            if b.returncode != 0:
                info["why_not_held"] = f"index.py build failed with code {b.returncode}; see index.log in the lane"
            else:
                def named(keeper):
                    with contextlib.suppress(OSError):        # the write after the wait reports a lane that cannot be written
                        write_lane(lane, {**info, "state": "opening", "holder_pid": keeper.pid})
                try:
                    proc, why = start_holder(root, lane, model, a.every, a.reserve, a.gpu_idle, named)
                except Exception:                     # start_holder has stopped the holder
                    put_back(lane, old)
                    raise
                except BaseException:                 # Ctrl-C: the record goes only when the holder is known to be gone
                    with contextlib.suppress(OSError, ValueError):
                        pid = (read_lane(lane) or {}).get("holder_pid")
                        if not pid or wait_for_keeper(pid, Path(lane) / "LANE.json", 0) is True:
                            put_back(lane, old)
                    raise
                info["held"], info["holder_pid"], info["why_not_held"] = proc is not None, proc and proc.pid, why
    try:
        write_lane(lane, info)
    except BaseException as exc:                      # no LANE.json names this holder, so nothing else would stop it
        left = stop_tree(proc) if proc else []
        if proc:
            drop_dead_note(lane, left == [])
        put_back(lane, old)
        if not isinstance(exc, OSError):
            raise
        unsure = f"; the holder is not confirmed stopped, check process {', '.join(map(str, left))}" if left else ""
        return say({"error": f"LANE.json could not be written: {exc}{unsure}"}, EXIT_FAILED)
    return say(info | ({"size_note": size_note} if size_note else {}))


# ---- changed ------------------------------------------------------------------------------------------------------

def changes(lane, info, refresh=True):
    """The lists come from lane's own walk. refresh=False skips the holder's refresh: for
    close, which stops the holder anyway, and for changed --no-refresh. {"error": why} when the root cannot be read."""
    refresh = ask_holder(lane, "/refresh", {}) if refresh else None
    root = info["root"]
    prefix = lane_prefix(root, lane)
    before = load_snapshot(lane)
    found = walk(root)
    after = {r: v for r, v in found.items() if not in_lane(r, prefix)}
    before = {r: v for r, v in before.items() if not in_lane(r, prefix)}
    added = sorted(r for r in after if r not in before)
    deleted = sorted(r for r in before if r not in after)
    changed = sorted(r for r in after if r in before and after[r] != before[r])
    unread = getattr(found, "unread", ())
    hidden = [r for r in deleted if any(u in ("", r) or r.startswith(u + "/") for u in unread)]
    if hidden:                                        # a folder that cannot be listed hides its files: they are not deleted
        return {"error": f"{len(unread)} folder(s) or entries under the root cannot be read, and {len(hidden)} file(s) counted at "
                         f"open sit there: they may still be there. Root: {root}; nothing was compared"}
    return {"lane": str(Path(lane).resolve()), "root": root, "since": info.get("opened"), "holder_refresh": refresh,
            "counts": {"added": len(added), "changed": len(changed), "deleted": len(deleted)},
            "added": added, "changed": changed, "deleted": deleted}


def need_lane(lane):
    try:
        info = read_lane(lane)
    except ValueError as exc:
        say({"error": str(exc)})
        return None
    if info is None:
        say({"error": f"not a lane: no LANE.json in {lane}"})
    return info


def root_gone(info):
    """Why the lists cannot be made, when the root is not a folder now or cannot be listed: an unplugged drive, a
    rename, a share that is offline, another login's folder. The walk would find nothing, and every file would be
    listed as deleted."""
    try:
        with os.scandir(info["root"]):
            there = True
    except (OSError, ValueError):
        there = False
    return None if there else f"the root is not there or cannot be read: {info['root']}; nothing was compared"


def cmd_changed(a):
    info = need_lane(a.lane)
    if info is None:
        return EXIT_NO_LANE
    gone = root_gone(info)
    if gone:
        return say({"error": gone}, EXIT_FAILED)
    ch = changes(a.lane, info, refresh=not a.no_refresh)
    return say(ch, EXIT_FAILED if "error" in ch else EXIT_OK)


# ---- check and compare --------------------------------------------------------------------------------------------

def unquote(s):
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1]
    return s


def squash(s):
    return " ".join(s.split())


def safe_rel(rel):
    """A path the disk check may open: inside the root, no secret name or folder. Same refusals as the holder."""
    if not rel or rel.startswith("/") or ":" in rel:
        return False
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    sys.path.insert(0, str(HERE))
    import packet                                     # the secret-name rules; standard library only
    return not (packet.secret_path(parts) or packet.looks_secret(parts[-1]))


def disk_lines(root, rel, wanted):
    """({line number: text} of the lines within MARGIN of a wanted one, None), or (None, why not). The text is None for
    a line longer than LINE_MAX. One pass over the file, and none past the last line needed."""
    if not safe_rel(rel):
        return None, "refused: outside the root, or a secret"
    p = Path(root) / rel
    try:
        real, base = p.resolve(), Path(root).resolve()
        if not real.is_relative_to(base):
            return None, "refused: outside the root"
        from packet import looks_secret, secret_path
        inside = real.relative_to(base).parts
        if secret_path(inside) or (inside and looks_secret(inside[-1])):     # a link, or a spelling Windows reads as another name
            return None, "refused: outside the root, or a secret"
        if not real.is_file():                        # a named pipe would block the open for ever; a folder has no lines
            return None, "the file is not on disk"
        need = {n for line in wanted for n in range(line - MARGIN, line + MARGIN + 1)}
        last, got, n = max(need), {}, 1
        # The path checked is the one opened, without waiting: a pipe put there since the check is seen on the handle.
        with open(real, encoding="utf-8", errors="replace", newline="\n",     # lines end at LF only, as in the rest of the tool
                  opener=lambda f, flags: os.open(f, flags | getattr(os, "O_NONBLOCK", 0))) as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return None, "the file is not on disk"
            while n <= last:
                s = fh.readline(LINE_MAX + 1)             # a longer line comes in pieces, so one not needed is passed over
                if not s:
                    break
                if n in need and n not in got:            # already there: a later piece of a line too long to read
                    got[n] = None if len(s) > LINE_MAX and not s.endswith("\n") else s.rstrip("\r\n")
                if s.endswith("\n"):
                    n += 1
    except PermissionError:                           # another login's folder, or a file another program holds
        return None, "the file cannot be read: permission denied"
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        return None, "the file is not on disk"
    except OSError as exc:                            # there, but not read: a cloud file not fetched, a share that dropped
        if exc.errno in (errno.EINVAL, errno.ENAMETOOLONG):       # no file can have this name: nothing says it is there
            return None, "the path cannot be read"
        return None, f"the file cannot be read: {exc.strerror or type(exc).__name__}"
    except (ValueError, RuntimeError):                # a NUL in the path, or a link that loops (Python 3.12 or older)
        return None, "the path cannot be read"
    return got, None


def confirm_on_disk(root, rel, line, quote, read=None):
    """read: what disk_lines gave for this file, when the caller already has it."""
    lines, why = read or disk_lines(root, rel, [line])
    if lines is None:
        return {"confirmed": False, "on_that_exact_line": False, "note": why}
    got = [(n, lines[n]) for n in range(line - MARGIN, line + MARGIN + 1) if n in lines]
    if any(s is None for _, s in got):
        return {"confirmed": False, "on_that_exact_line": False, "note": "refused: a line is too long to read"}
    q = squash(quote)
    window = squash(" ".join(s for _, s in got))
    from packet import has_quote
    return {"confirmed": has_quote(q, window), "on_that_exact_line": any(n == line and has_quote(q, squash(s)) for n, s in got),
            "note": "read from disk"}


def is_comment(raw):
    """A line starting with # is a comment, unless it is a row for a file named so: no space after the #, then a tab
    and a line number."""
    parts = raw.split("\t", 2)
    return raw.startswith("#") and not (len(parts) == 3 and not raw[1:2].isspace() and parts[1].strip().isdecimal())


def plain_rel(text):
    """A finding's path with forward slashes and without the "." and empty parts a model reply adds (./a, a//b, a/).
    ".." and a leading slash stay, to be refused."""
    rel = text.strip().replace("\\", "/")
    kept = "/".join(p for p in rel.split("/") if p not in ("", "."))
    return rel if rel.startswith("/") or not kept else kept


def tsv_lines(path):
    """The numbered lines of a findings or check file. Split at LF only: a form feed can sit in a quote, and so can a
    lone CR, which read_text would turn into LF. The CR of a CRLF ending is dropped."""
    for n, raw in enumerate(Path(path).read_bytes().decode("utf-8-sig").split("\n"), 1):
        yield n, raw[:-1] if raw.endswith("\r") else raw


def read_findings(path):
    rows = []
    for n, raw in tsv_lines(path):
        if not raw.strip() or is_comment(raw):
            continue
        parts = raw.split("\t", 2)
        if len(parts) < 3:
            raise ValueError(f"a finding needs path, line and quoted words, separated by tabs: {raw!r}")
        try:
            line = int(parts[1])
        except ValueError:
            raise ValueError(f"row {n}: line number must be a whole number: {parts[1]!r}") from None
        rel, quote = plain_rel(parts[0]), unquote(parts[2])
        if not rel or line < 1 or not quote.strip():
            raise ValueError(f"row {n} needs a path, positive line number and non-empty quote")
        rows.append((rel, line, quote))
    if not rows:
        raise ValueError("no findings to check")
    return rows


def open_out(a):
    """(path, open file) for check's rows. The default name never takes the file of another check in the same second."""
    if a.out:
        return Path(a.out), open(a.out, "w", encoding="utf-8", newline="\n")
    stem, n = f"check-{time.strftime('%Y%m%d-%H%M%S')}", 1
    while True:
        dest = Path(a.lane) / (f"{stem}.tsv" if n == 1 else f"{stem}-{n}.tsv")
        try:
            return dest, open(dest, "x", encoding="utf-8", newline="\n")
        except FileExistsError:
            n += 1


def holder_for(lane, root):
    """True when LIVE.json is there and does not name a root other than ROOT: a holder over another tree can confirm
    words that are not in this one."""
    try:
        live = read_live(lane)
        if live is None:
            return False
        held = live.get("root")
        if not isinstance(held, str) or not held:     # names no root: nothing says it is foreign
            return True
        return Path(held).resolve() == Path(root).resolve() or same_folder(held, root)
    except (OSError, ValueError, RuntimeError):       # a damaged note, or a root that cannot be a path
        return False


def cmd_check(a):
    info = need_lane(a.lane)
    if info is None:
        return EXIT_NO_LANE
    try:
        findings = read_findings(a.findings)
    except (OSError, ValueError) as exc:
        return say({"error": str(exc)}, EXIT_USAGE)
    answers = [None] * len(findings)
    if holder_for(a.lane, info["root"]):
        # The outer redirect is the one that puts stdout back: those inside ask_holder overlap between threads.
        with contextlib.redirect_stdout(io.StringIO()), ThreadPoolExecutor(ASK_AT_ONCE) as pool:
            for i in range(0, len(findings), ASK_AT_ONCE):
                # No answer can be a refusal of one path. A holder that does not give its status either is not
                # answering at all: the rest go straight to the disk, not each through its own timeout.
                if None in answers[max(0, i - ASK_AT_ONCE):i] and ask_holder(a.lane, "/status", {}) is None:
                    break
                answers[i:i + ASK_AT_ONCE] = list(pool.map(
                    lambda f: ask_holder(a.lane, "/confirm", {"path": f[0], "line": f[1], "quote": f[2]}), findings[i:i + ASK_AT_ONCE]))
    wanted, read = {}, {}
    for rel, line, _ in findings:
        wanted.setdefault(rel, []).append(line)
    results = []
    for (rel, line, quote), out in zip(findings, answers):
        how = "holder"
        if out is None or (not out.get("confirmed") and out.get("found") is False):
            if rel not in read:
                read[rel] = disk_lines(info["root"], rel, wanted[rel])            # each file once, however many findings
            out, how = confirm_on_disk(info["root"], rel, line, quote, read[rel]), "disk"    # no holder, or a file it does not hold
        results.append({"path": rel, "line": line, "verdict": "CONFIRMED" if out.get("confirmed") else "NOT CONFIRMED",
                        "on_that_exact_line": bool(out.get("on_that_exact_line")), "quote": quote, "how": how, "note": out.get("note", "")})
    try:
        dest, fh = open_out(a)
        with fh:
            fh.write("# lane check: path, line, verdict, on that exact line, quoted words, how checked\n")
            for r in results:
                fh.write("\t".join([r["path"], str(r["line"]), r["verdict"], "yes" if r["on_that_exact_line"] else "no",
                                    squash(r["quote"]), r["how"]]) + "\n")
    except OSError as exc:
        return say({"error": f"the output file could not be written: {exc}", "results": results}, EXIT_FAILED)
    ok = sum(r["verdict"] == "CONFIRMED" for r in results)
    return say({"out": str(dest), "findings": len(results), "confirmed": ok, "not_confirmed": len(results) - ok, "results": results},
               EXIT_OK if ok == len(results) else EXIT_NOT_CONFIRMED)


def read_rows(path):
    """Keep all quotes at each location. Order and the choice of disk or holder are immaterial."""
    rows = {}
    for n, raw in tsv_lines(path):
        if not raw.strip() or is_comment(raw):
            continue
        p = raw.split("\t")
        if len(p) < 3:
            raise ValueError(f"{path}: a row needs at least path, line and a third column: {raw!r}")
        try:
            key = (plain_rel(p[0]), int(p[1]))
        except ValueError:
            raise ValueError(f"{path}: row {n}: line number must be a whole number: {p[1]!r} in {raw!r}") from None
        if p[2] in ("CONFIRMED", "NOT CONFIRMED") and len(p) >= 5:
            quote = squash(p[4])
            value = ("check", p[2], p[3], quote)
        else:
            quote = squash(unquote("\t".join(p[2:])))
            value = ("quote", quote)
        if not key[0] or key[1] < 1 or not quote:
            raise ValueError(f"{path}: expected a path, positive line number and non-empty quote: {raw!r}")
        rows.setdefault(key, []).append(value)
    if not rows:
        raise ValueError("no rows to compare")
    return {key: sorted(values) for key, values in rows.items()}


def cmd_compare(a):
    try:
        ra, rb = read_rows(a.file_a), read_rows(a.file_b)
    except (OSError, ValueError) as exc:
        return say({"error": str(exc)}, EXIT_USAGE)
    agree = [{"path": k[0], "line": k[1], "both": ra[k]} for k in sorted(ra) if k in rb and ra[k] == rb[k]]
    differ = [{"path": k[0], "line": k[1], "a": ra[k], "b": rb[k]} for k in sorted(ra) if k in rb and ra[k] != rb[k]]
    only_a = [{"path": k[0], "line": k[1], "a": ra[k]} for k in sorted(ra) if k not in rb]
    only_b = [{"path": k[0], "line": k[1], "b": rb[k]} for k in sorted(rb) if k not in ra]
    same = not (differ or only_a or only_b)
    return say({"agree_all": same, "counts": {"agree": len(agree), "differ": len(differ), "only_a": len(only_a), "only_b": len(only_b)},
                "differ": differ, "only_a": only_a, "only_b": only_b, "agree": agree}, EXIT_OK if same else EXIT_DIFFER)


# ---- close and status ---------------------------------------------------------------------------------------------

def verdicts(root, paths):
    out = []
    for rel in paths:
        if rel.rsplit("/", 1)[-1].upper() != "VERIFY-REPORT.MD":
            continue
        try:
            with open(Path(root) / rel, "rb") as raw:
                mark = raw.read(2)                    # Windows PowerShell 5.1 writes UTF-16, or UTF-8 with a mark
                raw.seek(0)
                encoding = "utf-16" if mark in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
                fh = io.TextIOWrapper(raw, encoding=encoding, errors="replace")
                # A line is taken LINE_MAX characters at a time: a huge report with no line end is not held whole.
                first = next((s.strip() for s in iter(lambda: fh.readline(LINE_MAX), "") if s.strip()), "(empty)")
        except OSError:
            first = "(could not be read)"
        out.append((rel, first))
    return out


def page_list(title, items):
    lines = [f"## {title} ({len(items)})", ""]
    lines += [f"- {r}" for r in items[:PAGE_LIST]] or ["- none"]
    if len(items) > PAGE_LIST:
        lines.append(f"- ... and {len(items) - PAGE_LIST} more (`lane.py changed` lists them all)")
    return lines + [""]


def wait_for_keeper(pid, seen=None, wait=5000):
    """Windows may still have holder.log open after the child has removed LIVE.json. True when the process has gone,
    False when it is still there after `wait` ms, None when Windows does not let this login look.
    seen: a file written while the holder ran. A process younger than that only has the holder's old id."""
    if type(pid) is not int or pid <= 0:
        return True
    if os.name != "nt":                               # no handle to wait on: look until it has gone or `wait` ms have passed
        end = time.monotonic() + wait / 1000
        while True:
            try:
                os.waitpid(pid, os.WNOHANG)           # collect it when open ran in this same process
            except OSError:                           # not a child of this process, as is usual
                pass
            try:
                os.kill(pid, 0)                       # signal 0 sends nothing, it only asks
            except ProcessLookupError:
                return True
            except OSError:                           # another login's process: the id is in use
                pass
            if (proc_stat(pid) or ("",))[0] == "Z":   # ended, and only waits to be collected
                return True
            if time.monotonic() >= end:
                return started_after(pid, seen)       # True when a later process only has the holder's old id
            time.sleep(0.05)
    import ctypes
    k, _ = windows_kernel()
    # SYNCHRONIZE, with QUERY_LIMITED_INFORMATION where that is given. Never terminate another process.
    handle = k.OpenProcess(0x00101000, False, pid) or k.OpenProcess(0x00100000, False, pid)
    if not handle:
        return True if ctypes.get_last_error() == 87 else None  # ERROR_INVALID_PARAMETER when the PID has gone
    try:
        started = started_at(k, handle) if seen else None
        try:
            if started and started > file_time(Path(seen).stat().st_mtime_ns + 2_000_000_000):    # FAT keeps even seconds
                return True
        except OSError:
            pass
        return k.WaitForSingleObject(handle, wait) == 0
    finally:
        k.CloseHandle(handle)


def started_after(pid, seen):
    """Linux and macOS: True when process `pid` started after the file `seen` was last written, so it only has the
    holder's old id. False when that cannot be told. `ps -o etime=` gives the age as [[dd-]hh:]mm:ss."""
    if not seen:
        return False
    try:
        r = subprocess.run(["ps", "-o", "etime=", "-p", str(pid)], capture_output=True, text=True, env=child_env(),
                           stdin=subprocess.DEVNULL, timeout=10)
        days, _, clock = r.stdout.strip().rpartition("-")
        age = 0
        for part in clock.split(":"):
            age = age * 60 + int(part)
        age += int(days or 0) * 86400
        return time.time() - age - 1 > os.stat(seen).st_mtime + 2     # a second for ps's grain; FAT keeps even seconds
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def has_ended(pid, seen):
    """True only when this process is known to be gone. Nothing is waited for."""
    if type(pid) is not int or pid <= 0:
        return False
    if os.name == "nt":
        return wait_for_keeper(pid, seen, 0) is True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        pass
    return started_after(pid, seen)                   # the id is in use: by the holder, or by a process born later


class Keeper:
    """The keeper an open that was cut short left behind, known by its process id alone, in the shape stop_tree takes."""

    def __init__(self, pid):
        self.pid = pid

    def poll(self):
        if os.name != "nt":                           # collect it when open ran in this same process
            with contextlib.suppress(OSError):
                os.waitpid(self.pid, os.WNOHANG)

    def kill(self):
        """Nothing: stop_tree asks this only when Windows does not say when the process started."""


def stop_abandoned(lane, pid, written):
    """Stop the holder of an open that was cut short: by /stop when it is live, else by ending keep and all it started.
    Returns the process ids not confirmed gone. written: LANE.json, which tells the keeper from a later process."""
    note = live_note(lane)
    if note.is_file() and ask_holder(lane, "/stop", {}) is not None:
        end = time.monotonic() + STOP_WAIT
        while note.is_file() and time.monotonic() < end:
            time.sleep(0.05)
        wait_for_keeper(pid, written)
    left = [] if wait_for_keeper(pid, written, 0) is True else stop_tree(Keeper(pid))
    drop_dead_note(lane, left == [])
    return left


def cmd_close(a):
    info = need_lane(a.lane)
    if info is None:
        return EXIT_NO_LANE
    if info.get("state") != "opening":
        return close_lane(a, info)
    with contextlib.ExitStack() as stack:             # the lock is kept to the end, so no new open starts meanwhile
        try:
            mine = stack.enter_context(opening(a.lane))
        except OSError as exc:
            return say({"error": f"the lane could not be opened for writing: {exc}; it may belong to another login",
                        "lane": str(a.lane)}, EXIT_FAILED)
        if not mine:
            return say({"error": "another open or close of this lane is still running", "lane": str(a.lane)}, EXIT_STATE)
        info = need_lane(a.lane)                      # read again: that open may have ended just before the lock was taken
        return EXIT_NO_LANE if info is None else close_lane(a, info)


def close_lane(a, info):
    abandoned = info.get("state") == "opening"        # cmd_close has the lock, so the open that wrote it is gone
    if info.get("state") != "open" and not abandoned:
        return say({"error": f"this lane is not open (state {info.get('state')}, closed {info.get('closed')})"}, EXIT_STATE)
    if abandoned:
        info["held"] = live_note(a.lane).is_file()    # the holder may have become live after its open was cut short
    try:                                              # before the walk and the page: a close refused for an unreadable note or a foreign holder writes nothing
        live = read_live(a.lane) if info.get("held") else None
    except ValueError as exc:
        return say({"error": f"{exc}; lane remains open"}, EXIT_FAILED)
    if live is not None and (not isinstance(live.get("root"), str) or not live["root"]
                             or (Path(live["root"]).resolve() != Path(info["root"]).resolve()
                                 and not same_folder(live["root"], info["root"]))):   # as open: one folder, typed two ways
        return say({"error": "foreign holder: check the lane before closing"}, EXIT_STATE)
    gone = root_gone(info)
    ch = {"error": gone} if gone else changes(a.lane, info, refresh=False)
    lost = ch.get("error")                            # close still stops the holder; the page says so and lists nothing as deleted
    if lost:
        ch = {"counts": None, "added": [], "changed": [], "deleted": []}
    closed = now()
    found = verdicts(info["root"], ch["added"] + ch["changed"])
    page = [f"# Lane closed: {info.get('note') or '(no note)'}", "",
            f"- Root: {info['root']}", f"- Opened: {info.get('opened')}", f"- Closed: {closed}",
            f"- Held by the holder: {'yes' if info.get('held') else 'no, by the count alone'}",
            f"- Not compared: {lost}" if lost else
            f"- Added {ch['counts']['added']}, changed {ch['counts']['changed']}, deleted {ch['counts']['deleted']}", "",
            "## Checkers' verdicts (first line of each VERIFY-REPORT.md added or changed)", ""]
    page += [f"- {rel}: {first if len(first) <= FIRST_LINE else first[:FIRST_LINE] + ' ...'}" for rel, first in found[:PAGE_LIST]] or ["- none found", ""]
    if len(found) > PAGE_LIST:
        page.append(f"- ... and {len(found) - PAGE_LIST} more (the output of this close lists them all)")
    if found:
        page.append("")
    if not lost:
        page += page_list("Added", ch["added"]) + page_list("Changed", ch["changed"]) + page_list("Deleted", ch["deleted"])
    dest = Path(a.page) if a.page else Path(a.lane) / "CLOSE.md"
    if dest.is_dir():                                 # found now, not after the holder has stopped
        return say({"error": f"the closing page could not be written: {dest} is a folder; lane remains open"}, EXIT_FAILED)
    draft = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")    # beside the page, and put in its place only once the holder has stopped
    try:
        try:
            # A file name can hold what UTF-8 cannot, an unpaired surrogate: written as \udc80, not refused.
            with open(draft, "w", encoding="utf-8", errors="backslashreplace", newline="\n") as fh:
                fh.write("\n".join(page))
        except OSError as exc:
            return say({"error": f"the closing page could not be written: {exc}; lane remains open"}, EXIT_FAILED)
        stopped, code, note, keeper = None, EXIT_OK, live_note(a.lane), info.get("holder_pid")
        written = Path(a.lane) / "LANE.json"              # open wrote it while the holder ran
        silent = False                                    # True when /stop got no answer: the holder may be gone
        if abandoned:
            left = stop_abandoned(a.lane, keeper, written)
            if left or note.is_file():
                which = f", check process {', '.join(map(str, left))}" if left else ""
                stale = f". If no holder is running, remove {note} and close again" if note.is_file() else ""
                return say({"error": f"the holder is not confirmed stopped{which}; the lane is not closed{stale}"}, EXIT_FAILED)
            stopped = True
        elif info.get("held") and note.is_file():
            silent = ask_holder(a.lane, "/stop", {}) is None
            if (silent and live and has_ended(live.get("pid"), note) and has_ended(keeper, written)
                    and note.is_file()):                  # looked at again: a holder that removed it on its way out did stop
                try:                                  # its own notice only: another holder may have started since
                    if (read_live(a.lane) or {}).get("pid") == live["pid"]:
                        note.unlink(missing_ok=True)
                except (OSError, ValueError) as exc:
                    return say({"error": f"the holder has already ended but {note} could not be removed: {exc}; lane remains open. "
                                         "Remove it and close again"}, EXIT_FAILED)
            end = time.monotonic() + STOP_WAIT
            while note.is_file() and time.monotonic() < end:
                time.sleep(0.05)
            stopped = not note.is_file() and wait_for_keeper(keeper, written)
            if stopped is False:
                code = EXIT_FAILED
        elif info.get("held"):                            # no notice, but an earlier close may have left the process ending
            stopped = wait_for_keeper(keeper, written)
            if stopped is False:
                code = EXIT_FAILED
        if code:
            error = "holder has not stopped yet; lane remains open"
            if silent and note.is_file():                 # a holder that died can leave LIVE.json, and its id to another process
                error += f". The holder did not answer /stop and {note} may be stale: if no holder is running, remove it and close again"
            return say({"error": error}, code)
        try:
            os.replace(draft, dest)
        except OSError as exc:                        # the holder has stopped; an earlier page is as it was
            return say({"error": f"the closing page could not be put in place: {exc}; lane remains open. Close again",
                        "page": str(dest), "holder_stopped": stopped}, EXIT_FAILED)
        info.update(state="closed", closed=closed, page=str(dest), holder_stopped=stopped)
        try:
            write_lane(a.lane, info)
        except OSError as exc:                            # the page is written and the holder stopped; only the state is not
            return say({"error": f"the closed state could not be recorded: LANE.json could not be written: {exc}; lane remains open. "
                                 "Close again", "page": str(dest), "holder_stopped": stopped}, EXIT_FAILED)
        done = {"state": "closed", "page": str(dest), "closed": closed, "counts": ch["counts"],
                "verdicts": [{"path": r, "first_line": f} for r, f in found], "holder_stopped": stopped}
        if lost:                                          # closed, but the step that compares failed: not a clean close
            return say({"error": f"{lost}. The lane is closed all the same", **done}, EXIT_FAILED)
        return say(done)
    finally:                                          # a close that was refused or cut short leaves no draft
        with contextlib.suppress(OSError):
            draft.unlink()


def cmd_status(a):
    info = need_lane(a.lane)
    if info is None:
        return EXIT_NO_LANE
    holder = ask_holder(a.lane, "/status", {})
    return say({"state": info.get("state"), "held": info.get("held"), "live": holder is not None,
                "since": info.get("closed") if info.get("state") == "closed" else info.get("opened"), "opened": info.get("opened"),
                "closed": info.get("closed"), "note": info.get("note"), "root": info.get("root"), "why_not_held": info.get("why_not_held"),
                "holder": holder})


def main(argv=None):
    ap = argparse.ArgumentParser(prog="lane.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("open", help="count ROOT, start the holder, write LANE.json")
    o.add_argument("root")
    o.add_argument("lane")
    o.add_argument("--model", help="the model folder for the holder (default: the one meaning_packet.py uses)")
    o.add_argument("--every", type=int, default=60, help="seconds between the holder's own refreshes")
    o.add_argument("--reserve", action="store_true", help="request Windows holder reservations until close")
    o.add_argument("--gpu-idle", type=int, default=30, help="release the embedding device when idle this long, 0 to retain it")
    o.add_argument("--note", default="", help="what the run is, for the closing page")
    c = sub.add_parser("changed", help="files added, changed and deleted since open")
    c.add_argument("lane")
    c.add_argument("--no-refresh", action="store_true",
                   help="do not ask the holder to re-read the changed files first: faster, and the lists are the same, "
                        "but a search straight after can miss recent edits")
    k = sub.add_parser("check", help="confirm each finding: path, line, quoted words, separated by tabs")
    k.add_argument("lane")
    k.add_argument("findings")
    k.add_argument("--out")
    m = sub.add_parser("compare", help="two check outputs or two findings files")
    m.add_argument("file_a")
    m.add_argument("file_b")
    s = sub.add_parser("close", help="write the closing page, stop the holder, set the state closed")
    s.add_argument("lane")
    s.add_argument("--page")
    t = sub.add_parser("status", help="opening, open or closed, held or not, since when")
    t.add_argument("lane")
    a = ap.parse_args(argv)
    return {"open": cmd_open, "changed": cmd_changed, "check": cmd_check, "compare": cmd_compare,
            "close": cmd_close, "status": cmd_status}[a.cmd](a)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
