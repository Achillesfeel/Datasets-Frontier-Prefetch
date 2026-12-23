"""Read a batch of relative GitHub REST endpoints through the existing gh login."""
import argparse
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout, as_completed
from email.utils import parsedate_to_datetime
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from packet import read_list_file  # noqa: E402  (the one list-file decoder)

REFUSED = "Supply a relative REST endpoint on the current GitHub host."
# The words alone are not enough: a 404 can say "Rate limiting is not enabled", and a jq error echoes the filter.
RATE_LIMITED = re.compile(r"HTTP 429|\A(?=.*HTTP 403).*rate limit", re.IGNORECASE | re.DOTALL)
SECONDARY_LIMIT = re.compile(r"secondary rate limit", re.IGNORECASE)
RETRY_AFTER = re.compile(r"retry[- ]after\W{0,3}(\d{1,9})", re.IGNORECASE)  # bounded: a longer run overflows the timer
PLACEHOLDER = re.compile(r"[{}]|:(owner|repo|branch)\b", re.ASCII)  # gh fills {owner} and the older :owner
DEADLINE_ERROR = "not finished before --deadline"
TOO_DEEP = "GitHub CLI output is JSON nested too deeply to process."
NOT_FINITE = "GitHub CLI output holds a number that JSON cannot carry (NaN or Infinity)."
CALL_TIMEOUT = 90
DEFAULT_DEADLINE = 110  # ends before a caller's 120-second tool timeout kills the batch with nothing printed
MAX_DEADLINE = 2000000  # about 23 days, in place of "inf": the longest wait every platform's timers accept
MAX_RETRY_WAIT = 60
SECONDARY_WAIT = 60  # GitHub asks for at least a minute after a secondary limit that states no Retry-After
LOOKUP_TIMEOUT = 10
RETRY_ROOM = 2  # seconds a retry needs before the deadline, or the wait for it is pointless
MAX_FAILED_LOOKUPS = 3  # lookups that fail, or that do not show the limit as spent


def endpoint(value):
    if not value or not value.isprintable() or any(c.isspace() for c in value):
        raise ValueError("Each REST endpoint must be a single path with URL-encoded spaces.")
    if value.startswith("//") or "\\" in value or "#" in value:
        raise ValueError(REFUSED)
    value = value[1:] if value.startswith("/") else value  # str.removeprefix needs Python 3.9
    parsed = urlsplit(value)
    path = parsed.path
    for _ in range(10):  # decode until stable, so %2e%2e and %252e%252e are both seen as ..
        decoded = unquote(path)
        if decoded == path:
            break
        path = decoded
    else:
        raise ValueError(REFUSED)
    if (parsed.scheme or parsed.netloc or not re.match(r"[a-zA-Z0-9]", path) or "\\" in path
            or ".." in path.split("/") or path.rstrip("/").lower() == "graphql"):
        raise ValueError(REFUSED)
    if PLACEHOLDER.search(value):  # the raw text only: gh does not fill percent-encoded braces
        raise ValueError("Write the full OWNER/REPO: gh would fill {owner}, {repo} or :owner, :repo, :branch from the "
                         "current folder. Write a literal colon there as %3A. Write literal braces as %7B and %7D.")
    return value


def parse_pages(raw):
    """gh api --paginate prints one JSON document per page: merge list pages, keep any other pages as a list."""
    decoder = json.JSONDecoder()
    docs, pos = [], 0
    while True:
        while pos < len(raw) and raw[pos].isspace():
            pos += 1
        if pos >= len(raw):
            break
        doc, pos = decoder.raw_decode(raw, pos)
        docs.append(doc)
    if not docs:
        return None
    if all(isinstance(d, list) for d in docs):
        return [item for d in docs for item in d]
    return docs


def failure(run):
    code = run.returncode
    error = run.stderr.decode("utf-8", errors="replace").strip()
    if code < 0:  # killed by a signal: report it the way a shell does (128 + signal)
        try:
            name = signal.Signals(-code).name
        except ValueError:
            name = f"signal {-code}"
        code = 128 - code
        error = f"GitHub CLI was killed by {name}." + (f" {error}" if error else "")
    return code, error or f"GitHub CLI exited with {code}."


def limit_name(path):
    """The rate_limit resource that a REST path counts against."""
    parts = path.partition("?")[0].lower().split("/")
    if parts[0] == "rate_limit":
        return "none"  # free, so a spent limit does not stop it
    if parts[0] != "search":
        return "core"
    return "code_search" if parts[1:2] == ["code"] else "search"


class Limits:
    """What the batch knows about spent rate limits, shared by its workers so that one lookup serves every row."""

    def __init__(self):
        self.lock = threading.Lock()  # one lookup at a time
        # Held during a lookup for that limit, so its rows wait for the answer and rows on other limits do not.
        self.locks = {name: threading.Lock() for name in ("none", "core", "search", "code_search")}
        self.holds = {}  # limit name -> (monotonic time it ends, sentence for the row's error)
        self.looked_at = float("-inf")
        self.failed_lookups = 0
        self.empty_lookups = {}  # limit name -> lookups that did not show it as spent

    def hold(self, name):
        """(seconds left, is it the secondary limit, sentence) for the longest hold on this limit, or None."""
        with self.locks[name]:
            now = time.monotonic()  # after any wait for a lookup, so the time left is the real one
            found = [(round(self.holds[key][0] - now, 3), key == "secondary", self.holds[key][1])
                     for key in (name, "secondary") if key in self.holds]
        return max((item for item in found if item[0] > 0), default=None)

    def pause(self, seconds):
        """Record a stated Retry-After. GitHub states one for its secondary limit, so it holds every row."""
        ends = time.monotonic() + seconds
        with self.lock:
            if ends > self.holds.get("secondary", (0,))[0]:
                self.holds["secondary"] = (ends, f"A rate-limited reply calls for a wait of {seconds} seconds. "
                                           "Try again after that.")

    def learn(self, gh, name, error, deadline_at):
        """Record a hold after a rate-limited reply. No hold is recorded when gh cannot show the limit as spent."""
        failed_at = time.monotonic()
        with self.locks[name], self.lock:
            if SECONDARY_LIMIT.search(error):  # rate_limit does not report this one, and asking counts against it
                if failed_at + SECONDARY_WAIT > self.holds.get("secondary", (0,))[0]:  # keep a longer stated wait
                    self.holds["secondary"] = (failed_at + SECONDARY_WAIT, "GitHub gives no reset time for a secondary "
                                               f"rate limit. Wait at least {SECONDARY_WAIT} seconds before you try "
                                               "again.")
                return
            if self.holds.get(name, (0,))[0] > failed_at or self.looked_at >= failed_at:
                return  # another worker has just asked
            if self.failed_lookups + self.empty_lookups.get(name, 0) >= MAX_FAILED_LOOKUPS:
                return
            timeout = LOOKUP_TIMEOUT if deadline_at is None else min(LOOKUP_TIMEOUT, deadline_at - failed_at)
            try:
                self.look_up(gh, max(timeout, 0.1))
                if self.holds.get(name, (0,))[0] <= failed_at:
                    self.empty_lookups[name] = self.empty_lookups.get(name, 0) + 1
            except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError,
                    OverflowError, RecursionError):
                self.failed_lookups += 1
            self.looked_at = time.monotonic()

    def look_up(self, gh, timeout):
        """Read rate_limit, which is free. --include adds GitHub's Date, so a wrong local clock does not matter."""
        run = subprocess.run([gh, "api", "--method", "GET", "--include", "--", "rate_limit"],
                             stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=True)
        text = run.stdout.decode("utf-8", errors="replace")
        date = re.search(r"^date:[ \t]*([^\r\n]+)", text, re.IGNORECASE | re.MULTILINE)
        now = parsedate_to_datetime(date.group(1)).timestamp() if date else time.time()
        for name, limit in json.loads(re.split(r"\r?\n\r?\n", text, maxsplit=1)[-1])["resources"].items():
            if limit["remaining"] == 0:
                reset = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(limit["reset"]))
                ends = time.monotonic() + max(limit["reset"] - now, 0) + 1  # both times are whole seconds
                self.holds[name] = (ends, f"GitHub's {name} rate limit is spent and resets at {reset}. "
                                    "Try again after that.")


def run_capped(command, timeout, max_bytes):
    """Run gh as subprocess.run does, but kill it once its output passes max_bytes. Returns (run, was it stopped)."""
    proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err, stopped = [], [], []

    def read_out():
        total = 0
        for chunk in iter(lambda: proc.stdout.read1(65536), b""):
            out.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                stopped.append(True)
                proc.kill()
                break

    readers = [threading.Thread(target=read_out, daemon=True),
               threading.Thread(target=lambda: err.append(proc.stderr.read()), daemon=True)]
    for reader in readers:
        reader.start()
    try:
        proc.wait(timeout=timeout)
    except BaseException:  # as subprocess.run does: no gh is left running after a timeout or Ctrl-C
        proc.kill()
        raise
    finally:
        for reader in readers:
            reader.join()
        proc.stdout.close()
        proc.stderr.close()
    return subprocess.CompletedProcess(command, proc.returncode, b"".join(out), b"".join(err)), bool(stopped)


def read_one(gh, path, jq, first_line=False, max_bytes=0, paginate=False, deadline_at=None, limits=None):
    command = [gh, "api", "--method", "GET"]
    if paginate:
        command.append("--paginate")
    if jq is not None:
        command.extend(("--jq", jq))
    command.extend(("--", path))
    row = {"path": path, "ok": False, "exit": 1, "data": None}
    waited = 0
    limits = Limits() if limits is None else limits
    name = limit_name(path)
    refused = None  # gh's own exit code and error from the last rate-limited reply
    # One paginated call fetches every page in turn, so only --deadline bounds it, not the per-call cap.
    cap = None if paginate and deadline_at is not None else CALL_TIMEOUT
    for attempt in range(4):
        hold = limits.hold(name)
        while hold:  # read again after each sleep: another worker's refusal may have moved the hold
            delay, secondary, why = hold
            room = float("inf") if deadline_at is None else deadline_at - time.monotonic() - RETRY_ROOM
            if secondary or deadline_at is None:
                room = min(room, MAX_RETRY_WAIT - waited)
            if delay > room:
                code, error = refused or (1, "Not requested.")
                row.update(exit=code, error=f"{error} {why}")
                return row
            if secondary or deadline_at is None:  # whenever the retry cap applied, the wait is spent from it
                waited += delay
            ends = time.monotonic() + delay
            time.sleep(delay)
            hold = limits.hold(name)
            if hold and time.monotonic() + hold[0] < ends + 1:
                break  # the hold that was just waited for, not a later one
        limit = cap
        if deadline_at is not None:
            remaining = deadline_at - time.monotonic()
            if remaining <= 0:
                row.update(exit=124, error=DEADLINE_ERROR)
                return row
            limit = remaining if cap is None else min(cap, remaining)
        try:
            if paginate and max_bytes:  # stop gh at the cap, so it requests no further pages
                run, stopped = run_capped(command, limit, max_bytes)
            else:
                run, stopped = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                              timeout=limit), False
        except subprocess.TimeoutExpired:
            row.update(exit=124, error=DEADLINE_ERROR if cap is None or limit < cap
                       else f"GitHub CLI timed out after {CALL_TIMEOUT} seconds.")
            return row
        except (OSError, ValueError) as exc:  # ValueError: a filter with a NUL cannot be an argument
            row["error"] = str(exc)
            return row
        if stopped:
            row.update(bytes=len(run.stdout),
                       error=f"response of at least {len(run.stdout)} bytes exceeds --max-bytes {max_bytes}; "
                             "gh was stopped there, so the size is a lower bound")
            return row
        if run.returncode:
            code, error = failure(run)
            limited = run.returncode > 0 and RATE_LIMITED.search(error)
            found = RETRY_AFTER.search(error)
            if limited:
                refused = code, error
            if limited and found:
                delay = int(found.group(1)) or 2 ** (attempt + 1)  # a stated 0 still gets the usual backoff
                limits.pause(delay)
                # A retry before the stated time is refused again, so a wait that does not fit is not shortened.
                if (attempt < 3 and delay <= MAX_RETRY_WAIT - waited
                        and (deadline_at is None or delay < deadline_at - time.monotonic() - RETRY_ROOM)):
                    continue  # the top of the loop does the wait
            elif limited:
                limits.learn(gh, name, error, deadline_at)
                hold = limits.hold(name)
                if hold and attempt < 3:
                    continue  # the top of the loop waits for the reset, or stops when it is too far away
                if hold:
                    error = f"{error} {hold[2]}"
            if attempt < 3 and limited and not found:
                delay = min(2 ** (attempt + 1), MAX_RETRY_WAIT - waited)
                # A wait that reaches the deadline leaves no time to retry, so gh's own error is returned now.
                if delay > 0 and (deadline_at is None or delay < deadline_at - time.monotonic() - RETRY_ROOM):
                    waited += delay
                    time.sleep(delay)
                    continue
            row.update(exit=code, error=error)
            return row
        if max_bytes and len(run.stdout) > max_bytes:
            row.update(bytes=len(run.stdout),
                       error=f"response of {len(run.stdout)} bytes exceeds --max-bytes {max_bytes}")
            return row
        try:
            raw = run.stdout.decode("utf-8")
        except UnicodeDecodeError:
            raw = run.stdout.decode("utf-8", errors="replace")
            row["warning"] = "GitHub CLI output contained invalid UTF-8; bytes were replaced."
        # gh applies --jq to JSON only, so filtered output is a field's text, whatever it starts with.
        if not jq and raw.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
            row.update(error="GitHub CLI returned an HTML page instead of an API response.")
            return row
        try:
            if jq is not None:
                data = raw.partition("\n")[0].rstrip("\r") if first_line else raw.rstrip("\r\n")
            elif paginate:
                data = parse_pages(raw)
            else:
                data = json.loads(raw) if raw.strip() else None
        except ValueError as exc:
            row.update(error=f"GitHub CLI output is not JSON: {exc}")
            return row
        except RecursionError:
            row.update(error=TOO_DEEP)
            return row
        if not raw.strip():
            row["note"] = ("--jq produced no output: the filter may not fit this reply" if jq is not None
                           else "empty response")
        row.update(ok=True, exit=0, data=data)
        return row
    return row


def find_gh(environ=None):
    """The GitHub CLI from an absolute PATH entry only.

    shutil.which also looks in the current folder on Windows (unless
    NoDefaultCurrentDirectoryInExePath is set), so a gh.exe inside a cloned
    repository would run with the user's GitHub login.
    """
    environ = os.environ if environ is None else environ
    name = "gh.exe" if os.name == "nt" else "gh"
    for folder in environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip().strip('"')
        if not folder or not os.path.isabs(folder):
            continue
        candidate = os.path.join(folder, name)
        if os.path.isfile(candidate) and (os.name == "nt" or os.access(candidate, os.X_OK)):
            return candidate
    return None


def list_entries(text):
    """One endpoint per line, optionally followed by a tab and a --jq filter for that endpoint only."""
    entries = []
    for line in re.split(r"\r\n|\r|\n", text):  # these only: splitlines also cuts at a form feed or U+2028 inside a filter
        line = line.strip()
        if not line:
            continue
        path, tab, jq = line.partition("\t")
        entries.append((path.strip(), jq.strip() if tab and jq.strip() else None))
    return entries


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*")
    parser.add_argument("--list-file", type=Path)
    parser.add_argument("--jobs", type=int, choices=range(1, 17), default=8, metavar="1..16")
    parser.add_argument("--jq", help="Project each response using gh's jq filter.")
    parser.add_argument("--first-line", action="store_true", help="Keep the first line of each --jq text result.")
    parser.add_argument("--paginate", action="store_true",
                        help="Fetch every page of list endpoints (gh api --paginate). Without --jq, array pages are "
                             "merged and object pages come back as a list of pages, even for one page.")
    parser.add_argument("--max-bytes", type=int, default=1000000,
                        help="Fail a response larger than this many bytes (default 1000000; 0 means no cap).")
    parser.add_argument("--deadline", type=float, default=DEFAULT_DEADLINE, metavar="SECONDS",
                        help=f"Overall time limit (default {DEFAULT_DEADLINE}, under a 120-second shell tool "
                             "timeout); unfinished requests become exit 124 rows.")
    parser.add_argument("--jsonl", action="store_true",
                        help="Print each row as a JSON line (with 'index') as soon as it finishes.")
    args = parser.parse_intermixed_args(argv)
    if args.first_line and args.paginate:
        parser.error("--first-line cannot be combined with --paginate: it would keep only the first line "
                     "of all pages together. Use --jq with --paginate and take the lines you need.")
    if args.max_bytes < 0:
        parser.error("--max-bytes must be 0 or greater.")
    if not args.deadline > 0:
        parser.error("--deadline must be greater than 0.")
    args.jq = args.jq or None  # an empty filter is no filter, as in a list file
    entries = [(path, args.jq) for path in args.paths]
    try:
        if args.list_file:
            entries.extend((path, jq if jq is not None else args.jq)
                           for path, jq in list_entries(read_list_file(args.list_file)))
        entries = [(endpoint(path), jq) for path, jq in entries]
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if not entries:
        parser.error("Name at least one REST endpoint.")
    if args.first_line and any(jq is None for _, jq in entries):
        parser.error("--first-line requires a --jq filter for every endpoint.")
    paths = [path for path, _ in entries]
    gh = find_gh()
    if not gh:
        parser.error("GitHub CLI (gh) is unavailable in this task: no executable gh in any absolute PATH folder. "
                     "If gh works in your terminal, add its folder to the PATH of the program that starts this one. "
                     f"PATH={os.environ.get('PATH', '')}")
    deadline_at = time.monotonic() + min(args.deadline, MAX_DEADLINE)
    rows = [None] * len(paths)
    limits = Limits()

    def emit(i, row):
        try:  # inside a list, so the row is nested as deeply here as in the final print
            text = json.dumps([{"index": i, **row}], allow_nan=False)[1:-1]
        except (RecursionError, ValueError) as exc:  # ValueError: 1e999 is read as inf, which JSON cannot carry
            row = {"path": paths[i], "ok": False, "exit": 1, "data": None,
                   "error": TOO_DEEP if isinstance(exc, RecursionError) else NOT_FINITE}
            text = json.dumps({"index": i, **row}, allow_nan=False)
        rows[i] = row
        if args.jsonl:
            print(text, flush=True)

    pool = ThreadPoolExecutor(max_workers=min(args.jobs, len(paths)))
    try:
        futures = [pool.submit(read_one, gh, path, jq, args.first_line, args.max_bytes,
                               args.paginate, deadline_at, limits) for path, jq in entries]
        index = {future: i for i, future in enumerate(futures)}
        pending = set(futures)
        while pending:
            left = max(0, deadline_at - time.monotonic())
            try:  # one second at a time, because Windows holds back Ctrl-C until a wait ends
                for future in as_completed(pending, timeout=min(left, 1)):
                    pending.discard(future)
                    try:
                        row = future.result()
                    except Exception as exc:  # one failed worker must not lose the other rows
                        row = {"path": paths[index[future]], "ok": False, "exit": 1, "data": None,
                               "error": f"{type(exc).__name__}: {exc}"}
                    emit(index[future], row)
            except FuturesTimeout:
                if left <= 1:
                    break
        for i, row in enumerate(list(rows)):
            if row is None:
                emit(i, {"path": paths[i], "ok": False, "exit": 124, "data": None, "error": DEADLINE_ERROR})
    except KeyboardInterrupt:  # print the finished rows now: the caller exits with 130 and never comes back here
        if not args.jsonl:
            done = [row or {"path": paths[i], "ok": False, "exit": 130, "data": None,
                            "error": "interrupted before it finished"}
                    for i, row in enumerate(rows)]
            try:
                print(json.dumps(done, allow_nan=False), flush=True)
            except (OSError, ValueError):
                pass
        raise
    finally:
        try:
            pool.shutdown(wait=False, cancel_futures=True)
        except TypeError:  # Python 3.8 has no cancel_futures
            pool.shutdown(wait=False)
    if not args.jsonl:
        print(json.dumps(rows, allow_nan=False), flush=True)
    return 0 if all(row["ok"] for row in rows) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:  # a normal exit would wait for the workers, which may sleep for a minute and then call gh
        print("Interrupted.", file=sys.stderr, flush=True)
        os._exit(130)
    except BrokenPipeError:  # the reader closed the pipe (| head): stop quietly, as a shell reports SIGPIPE (128 + 13)
        os._exit(141)  # skips the flush of the closed stdout and the wait for the workers
