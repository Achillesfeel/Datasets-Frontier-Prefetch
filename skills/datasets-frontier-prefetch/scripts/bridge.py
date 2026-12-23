"""Bridge : how an agent reaches a live directory and checks one thing exactly.

Standard library only. It reads LIVE.json in the index folder to find the holder, and asks it. Nothing here opens
the project. The holder searches its index but reads the current file from disk for each confirm request.

  bridge.py INDEX status
  bridge.py INDEX confirm PATH LINE "quoted text"     is this text really at this place? yes or no, with the lines
  bridge.py INDEX lines PATH FIRST LAST               the exact lines
  bridge.py INDEX find "exact text" [--limit 20]      every place it appears; identical copies are counted once
  bridge.py INDEX ask "plain words" [--max-bytes 24000] [--out FILE]     a packet of the most relevant code
  bridge.py INDEX copies PATH                         where else the identical file exists
  bridge.py INDEX refresh                             fold in what changed on disk, now

INDEX can be left out when the PREFETCH_LIVE variable names it. Paths are relative to the live directory, with
forward slashes. Exit 0 with an answer, 2 for bad usage (too many arguments too: confirm never checks a part of a quote
the shell split up) or an --out that cannot be written, 3 when the directory is not live
or its reply is not whole JSON, 3 also when the holder is still working and did not answer in time (it then prints
"live": true, "busy": true: ask again, do not start a second holder), 4 when the holder refused or gave an answer this cannot read. Put quotes around the text of find and ask: if the shell splits it, a word in it that
reads like a flag can be taken as one.
"""
import errno
import json
import os
import shutil
import socket
import sys
from pathlib import Path


TAKES = {"status": 0, "confirm": 3, "lines": 3, "find": 1, "ask": 1, "copies": 1, "refresh": 0, "stop": 0}   # texts after the verb
FLAGS = {"find": ("--limit",), "ask": ("--max-bytes", "--out")}


class Busy(OSError):
    """The connection to the holder was made, but its answer did not come in time."""


def post(port, token, path, payload):
    """(status, body) from the holder on this computer. A plain socket: it starts far quicker than urllib.request, which
    is most of a call's time, and it never goes through a proxy, so the token stays on the machine."""
    data = json.dumps(payload).encode("utf-8")
    head = (f"POST {path} HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nContent-Type: application/json\r\nX-Token: {token}\r\n"
            f"Content-Length: {len(data)}\r\n\r\n")
    with socket.create_connection(("127.0.0.1", port), timeout=600) as s:
        try:
            s.sendall(head.encode("latin-1") + data)
            with s.makefile("rb") as r:
                first, size = r.readline().split(None, 2), None
                if len(first) < 2 or not first[0].startswith(b"HTTP/"):
                    raise ValueError("the answer is not HTTP")
                for line in iter(r.readline, b""):
                    name, _, value = line.partition(b":")
                    if name.lower() == b"content-length":
                        size = int(value)
                    if not line.strip():
                        break
                body = r.read() if size is None else r.read(size)
        except socket.timeout as exc:       # only once connected: a connect that times out is not a busy holder
            raise Busy(str(exc)) from exc
    if size is not None and len(body) < size:
        raise ValueError("the answer was cut short")
    return int(first[1]), body


def call(index, path, payload):
    note = Path(index) / "LIVE.json"
    if not note.is_file():
        print(json.dumps({"live": False, "note": f"no LIVE.json in {index}: the holder is not running"}))
        sys.exit(3)
    try:
        n = json.loads(note.read_text(encoding="utf-8"))
        port, token = int(n["port"]), n["token"]
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:     # OverflowError: a port of Infinity or 1e999
        print(json.dumps({"live": False, "note": f"LIVE.json is there but not usable: {type(exc).__name__}: {exc}"}))
        sys.exit(3)
    try:
        status, body = post(port, token, path, payload)
        if 200 <= status < 300:
            return json.loads(body)
    except Busy as exc:
        print(json.dumps({"live": True, "busy": True, "note": f"the holder is still working and did not answer in time: {exc}; "
                          "ask again, do not start a second holder"}))
        sys.exit(3)
    except (OSError, ValueError, OverflowError) as exc:
        what = "no usable answer came from the holder" if isinstance(exc, ValueError) else "the holder does not answer"
        print(json.dumps({"live": False, "note": f"LIVE.json is there but {what}: {exc}"}))
        sys.exit(3)
    print(body.decode("utf-8", "replace"))
    sys.exit(4)


def utf8_out():
    # Run with -I, Python ignores PYTHONUTF8, so on Windows a pipe gets cp1252 and an arrow in a held line
    # raised UnicodeEncodeError (a ValueError), which read as bad usage. Write UTF-8, and never crash on a character.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def main(argv):
    utf8_out()
    args = list(argv)
    index = os.environ.get("PREFETCH_LIVE") if args and args[0] in TAKES else (args.pop(0) if args else None)
    if not index or not args or args[0] not in TAKES:
        print(__doc__)
        return 2
    verb, rest = args[0], args[1:]
    opt, flags = {}, FLAGS.get(verb, ())
    for k in range(0, len(rest) if flags and len(rest) % 2 else 0, 2):      # TEXT at k, only flag and value pairs around it:
        if all(x in flags for x in rest[:k:2] + rest[k + 1::2]):            # TEXT is never a flag here, even when it reads like
            pairs = rest[:k] + rest[k + 1:]                                 # one. The first place that fits is taken
            opt, rest = dict(zip(pairs[::2], pairs[1::2])), [rest[k]]
            break
    while len(rest) > 1 and any(flag in rest for flag in flags):
        for flag in flags:
            if flag in rest:
                i = rest.index(flag)
                if i + 1 >= len(rest):
                    print(f"{flag} needs a value\n\n{__doc__}")
                    return 2
                opt[flag] = rest[i + 1]
                del rest[i:i + 2]
    if len(rest) != TAKES[verb]:
        print(f"{verb} takes {TAKES[verb]} argument(s) and got {len(rest)}; put quotes around a text with spaces\n\n{__doc__}")
        return 2
    try:                                    # the numbers the user typed: only these are bad usage
        if verb == "confirm":
            rest[1] = int(rest[1])
        elif verb == "lines":
            rest[1], rest[2] = int(rest[1]), int(rest[2])
        elif verb == "find":
            opt["--limit"] = int(opt.get("--limit", 20))
        elif verb == "ask":
            opt["--max-bytes"] = int(opt.get("--max-bytes", 24000))
    except ValueError:
        print(__doc__)
        return 2
    try:
        if verb == "confirm":
            out = call(index, "/confirm", {"path": rest[0], "line": rest[1], "quote": rest[2]})
            print("\n".join([("CONFIRMED" if out.get("confirmed") else "NOT CONFIRMED") + (" on that exact line" if out.get("on_that_exact_line") else "")
                             + f": {out.get('note', '')}"] + [f"{n:5}  {s}" for n, s in out.get("lines", [])]))
            return 0
        if verb == "lines":
            out = call(index, "/lines", {"path": rest[0], "first": rest[1], "last": rest[2]})
            print("\n".join([f"{rest[0]}: {out.get('note', '')}"] + [f"{n:5}  {s}" for n, s in out.get("lines", [])]))
            return 0
        if verb == "find":
            out = call(index, "/find", {"text": rest[0], "limit": opt["--limit"]})
            shown = [f"{out['places_in_all']} places in all; showing {len(out['shown'])} distinct"]
            for h in out["shown"]:
                shown.append(f"{h['path']}:{h['line']}  {h['text']}" + (f"   ({h['identical_places']} identical places)" if h["identical_places"] > 1 else ""))
            print("\n".join(shown))        # read whole before any of it is printed: a bad answer leaves no half list
            return 0
        if verb == "ask":
            out = call(index, "/ask", {"report": rest[0], "max_bytes": opt["--max-bytes"]})
            if not isinstance(out.get("packet"), str):      # before anything is written to --out
                raise ValueError("it holds no packet")
            if "--out" in opt:
                try:
                    # Written beside the file and renamed onto it: a write that fails keeps the packet that was there.
                    # A link is followed, and a device (NUL) is written as it is: nothing can be renamed onto one.
                    real = part = opt["--out"]
                    if os.path.isfile(real) or not os.path.exists(real):    # as given: a link to a pipe resolves to no path
                        real = os.path.realpath(real)
                        part = f"{real}.{os.getpid()}.tmp"
                    try:
                        with open(part, "w", encoding="utf-8", errors="replace", newline="\n") as f:     # Path.write_text takes newline= only from 3.10
                            if part != real and os.path.isfile(real):
                                shutil.copymode(real, part)        # a packet only its owner could read stays so
                            f.write(out["packet"])
                        if part != real:
                            os.replace(part, real)
                    except BaseException:       # Ctrl-C too: no half packet is left behind
                        if part != real:
                            try:
                                os.unlink(part)
                            except OSError:
                                pass
                        raise
                except OSError as exc:
                    print(f"cannot write --out {opt['--out']}: {type(exc).__name__}: {exc}")
                    return 2
                print(json.dumps({k: v for k, v in out.items() if k != "packet"}))
            else:
                print(out["packet"])
            return 0
        if verb == "copies":
            print(json.dumps(call(index, "/copies", {"path": rest[0]}), indent=1))
            return 0
        print(json.dumps(call(index, "/" + verb, {}), indent=1))
        return 0
    except (ValueError, KeyError, TypeError, AttributeError) as exc:    # valid JSON of another shape: a list, null, a key not there
        print(f"unexpected answer from the holder: {exc if type(exc) is ValueError else f'{type(exc).__name__}: {exc}'}")
        return 4


if __name__ == "__main__":
    code = 0
    try:
        try:
            code = main(sys.argv[1:])
        except SystemExit as exc:       # call() exits 3 or 4 itself; flush before leaving all the same
            code = exc.code
        sys.stdout.flush()
    except OSError as exc:
        if not isinstance(exc, BrokenPipeError) and exc.errno not in (errno.EINVAL, errno.EPIPE):
            raise
        # The reader closed the pipe early (`| head`): that is no error and no traceback. Windows says so with
        # errno 22, not BrokenPipeError. Point stdout at the null device so the flush Python does at exit is quiet too.
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError):
            pass
    sys.exit(code)
