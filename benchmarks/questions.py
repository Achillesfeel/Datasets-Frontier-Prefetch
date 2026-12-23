"""Recreate the twelve public questions. No network, remote calls or downloads."""

import argparse
import json
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/datasets-frontier-prefetch/scripts"
CASES = [
    ("Where does a rate limited request honour the retry delay?", "prefetch.py", "delay = min(int(found"),
    ("How are several pages of issues combined into one list?", "prefetch.py", "return [item for d in docs"),
    ("If a path is wrong how is a unique file with that name found?", "packet.py", "hits = [p for p in tree"),
    ("What decides if a changed file with the same size needs indexing again?", "index.py", "if done.get(rel) != now"),
    ("How does the live directory check a quote on the exact line?", "holder.py", "exact = any(n == line"),
    ("How do we skip hashing files whose size is unique?", "count.py", "todo = [f for f in files"),
    ("Where is an oversized GitHub response rejected?", "prefetch.py", "if max_bytes and len(run.stdout) > max_bytes:"),
    ("How is a folder checked to keep file reads inside the root?", "packet.py", "if not target.is_relative_to(root)"),
    ("How does the folder summary decide which text files come first?", "folder_packet.py", "return sorted(texts, key=lambda"),
    ("How is a stalled graphics card detected?", "holder.py", "over = time.monotonic()"),
    ("Which files does the count hash in parallel?", "count.py", "for f, h in zip(part, pool.map"),
    ("Where does the lane fall back to checking a finding from disk?", "lane.py", "out, how = confirm_on_disk"),
]


def command(script, *args, **options):
    out = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", str(SCRIPTS / script), *map(str, args)],
        stdout=subprocess.PIPE, check=True, **options,
    )
    return json.loads(out.stdout)


def score(directory, root):
    found = 0
    for i, (_, filename, match) in enumerate(CASES):
        rel = "skills/prefetch/scripts/" + filename  # Pinned historical input, not the installed skill.
        # As the packet tools number lines: split at LF only, a trailing CR dropped. splitlines() breaks at more.
        lines = [x.rstrip("\r") for x in (root / rel).read_bytes().decode("utf-8").split("\n")]
        target = [(n, line) for n, line in enumerate(lines, 1) if match in line]
        if len(target) != 1:
            raise ValueError(f"Expected one reference in {rel}. Check the pinned input revision.")
        n, line = target[0]
        body = (directory / f"q{i:02d}.md").read_bytes().decode("utf-8")
        for section in body.split("\n### ")[1:]:
            # The packet may be CRLF, or carry the CR of a CRLF source line: compare without it.
            if section.startswith(rel + " lines ") and f"{n:5}  {line}" in [
                    x.rstrip("\r") for x in section.split("\n")]:
                found += 1
                break
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Prefetch 1.7.0 source. See README for the revision.")
    parser.add_argument("--model", type=Path, help="Also use this locally available ONNX model")
    parser.add_argument("--device", default="auto", help="Cold runs only. The holder chooses its own device.")
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    with tempfile.TemporaryDirectory() as scratch:
        base = Path(scratch)
        reports, lane = base / "reports", base / "lane"
        reports.mkdir()
        for i, (question, _, _) in enumerate(CASES):
            (reports / f"q{i:02d}.md").write_text(question + "\n", encoding="utf-8")
        modes = {"keyword": ["--keywords-only"]}
        result = {"questions": len(CASES)}
        opened = False
        try:
            if args.model:
                start = time.perf_counter()
                opened = True                         # set first: a failed open may have started the holder
                meta = command("lane.py", "open", root, lane, "--model", args.model.resolve(), "--every", 60)
                result["open_seconds"] = round(time.perf_counter() - start, 3)
                if not meta["held"]:
                    raise RuntimeError(meta["why_not_held"])
                modes.update(cold=["--model-dir", args.model.resolve(), "--device", args.device],
                             held=["--live-index", lane / "index"])
            for rep, order in enumerate((("keyword", "cold", "held"), ("held", "cold", "keyword"),
                                         ("cold", "keyword", "held"))):
                for method in order:
                    if method not in modes:
                        continue
                    packets = base / f"{method}-{rep}"
                    start = time.perf_counter()
                    rows = command("meaning_packet.py", "--root", root, "--reports-dir", reports,
                                   "--out-dir", packets, "--max-bytes", 8000, "--wide-bytes", 24000,
                                   "--code-first", *modes[method])
                    elapsed = time.perf_counter() - start
                    expected = "keywords" if method == "keyword" else "keywords+meaning"
                    if len(rows) != len(CASES) or not all(r["ok"] and r["method"] == expected for r in rows):
                        raise RuntimeError("Packet failed or changed retrieval mode")
                    trial = result.setdefault(method, {"seconds": [], "hits_8k": [], "hits_24k": []})
                    trial["seconds"].append(round(elapsed, 3))
                    trial["hits_8k"].append(score(packets, root))
                    trial["hits_24k"].append(score(packets / "wide", root))
                    trial["median_seconds"] = statistics.median(trial["seconds"])
                    trial["device"] = rows[0].get("ran_on")
            job = base / "job"
            group = command("questions.py", "pack", base / "keyword-0", job, "--size", 4)
            result["reader_packets"] = group["packets"]
            if group["packets"] != -(-len(CASES) // 4):
                raise RuntimeError("Unexpected number of groups")
        finally:
            if opened:
                try:
                    stopped = command("lane.py", "close", lane)
                    result["stopped"] = stopped.get("holder_stopped")
                except Exception as exc:              # keep the measurements and the first error
                    result.update(stopped=False, close_error=str(exc))
                    print(f"lane.py close failed: {exc}", file=sys.stderr)  # the result is not printed if the run failed
        print(json.dumps(result, indent=2))
        if "close_error" in result:
            sys.exit(1)                               # as before: a failed close is a failed run


if __name__ == "__main__":
    main()
