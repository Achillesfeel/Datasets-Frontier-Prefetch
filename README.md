<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/banner-dark.png">
  <img src=".github/assets/banner-light.png" alt="Datasets Frontier Prefetch" width="100%">
</picture>

# Datasets Frontier Prefetch

**Ask a dozen questions about a codebase. Read the relevant lines once.**

Prefetch finds the code behind a question, keeps the original file names and line numbers, and packs the evidence for a person or an agent. When a project changes, check a quote against the file on disk. The local scripts can do this without a paid model call.

[Try the search](#try-the-search) · [Keep a project in RAM](#keep-a-project-in-ram) · [Reproduce the numbers](benchmarks/README.md) · [Pair with Bare Agents](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents)

## Try the search

From the repo root with Python 3.10 or later, run the example question against Prefetch itself. Use `python3` where required.

```sh
python -I -B skills/datasets-frontier-prefetch/scripts/meaning_packet.py --root skills/datasets-frontier-prefetch/scripts --report benchmarks/question.md --out-dir demo-packets --keywords-only --code-first --max-bytes 8000 --wide-bytes 24000
```

Expect exit 0 and one row with `"ok": true` and `"method": "keywords"`. Open `demo-packets/question.md`. Look for the numbered code that handles a rate limit. If the small packet misses the implementation, try `demo-packets/wide/question.md`. Both come from the same search. The run reads local files, makes no model call and leaves nothing running.

## What changed in the benchmark

These earlier measurements use the same fixed public source, twelve implementation questions and three runs per method. The current release adds batched searches and in-memory keyword reuse. A hit means the packet included a preselected file, line number and exact source line.

| Method | Median for 12 questions | Hits at 8 kB | Hits at 24 kB |
|---|---:|---:|---:|
| Keywords only | **0.15 s** | 9/12 | 11/12 |
| Load the embedding model and index for each batch | 4.80 s | 9/12 | 11/12 |
| Reuse the live RAM index | **1.215 s** | **10/12** | 11/12 |

The live lane took 5.53 seconds to open on the test machine. After that, repeated batches took **roughly a quarter of the cold search time**. Keywords were fastest for this small tree. Retrieval coverage does not tell you whether an answer is correct. [Method, hardware and raw results](benchmarks/README.md)

## Choose the shortest route

| When you need | Use |
|---|---|
| A known line or two | Read the file directly |
| A file mentioned in a brief | [Code packet](skills/datasets-frontier-prefetch/references/packets.md) |
| A complete set of files for a patch | [Whole files and a hash manifest](skills/datasets-frontier-prefetch/references/job-packets.md) |
| Relevant code without knowing file names | [Meaning packets](skills/datasets-frontier-prefetch/references/meaning-packets.md) |
| A large tree and its likely copies | [Count and inspect the gaps](skills/datasets-frontier-prefetch/references/live-directory.md#count-first) |
| Several independent GitHub reads | [Batch read-only requests](skills/datasets-frontier-prefetch/references/github-reads.md) |
| Commit subjects already on disk | [Local Git](skills/datasets-frontier-prefetch/references/local-git.md) |

## Keep a project in RAM

Install the [optional local model and runtime](skills/datasets-frontier-prefetch/references/meaning-packets.md#add-meaning-ranking) first. Replace `MODEL` with its directory. Keep the lane and output outside the indexed folder.

```sh
python -I -B skills/datasets-frontier-prefetch/scripts/lane.py open skills/datasets-frontier-prefetch/scripts demo-lane --model MODEL --gpu-idle 30
python -I -B skills/datasets-frontier-prefetch/scripts/lane.py status demo-lane
```

`open` can exit 0 without a held index. Check both `held` and `live` in the status before using it. `held` false means the lane has a count only, and `why_not_held` gives the reason. `live` shows whether the holder answers now. Run new questions against the index while the background holder is up. The GPU can unload between batches while the index stays in RAM.

```sh
python -I -B skills/datasets-frontier-prefetch/scripts/meaning_packet.py --root skills/datasets-frontier-prefetch/scripts --live-index demo-lane/index --report benchmarks/question.md --out-dir live-packets --code-first
python -I -B skills/datasets-frontier-prefetch/scripts/lane.py changed demo-lane
python -I -B skills/datasets-frontier-prefetch/scripts/lane.py close demo-lane
```

Close a lane you own even if a search fails. Expect `"state": "closed"` and, for a held lane, `"holder_stopped": true`. Read `demo-lane/CLOSE.md`. The disk index remains for reuse. Keep it private because it contains source text. [Refresh, compare and close](skills/datasets-frontier-prefetch/references/live-directory.md)

Search uses an index that can miss edits preserving both size and timestamp. Use `bridge.py confirm` to check the current file on disk, even after such an edit. Restart older holders to pick up this behaviour. [Limits](skills/datasets-frontier-prefetch/references/live-directory.md#limits)

## Hand the work over

Group short questions from one project and give [Bare Agents](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents) the generated instructions. In one live run, **three readers returned twelve quotes that matched the current source**. There was also one load check. Judge the meaning separately. [Check the answers and retry only missing evidence](skills/datasets-frontier-prefetch/references/meaning-packets.md#grouped-questions)

Prefetch never launches those readers. Review each packet before sharing it. Exclusions check names and can miss sensitive text inside ordinary files.

## Install in Claude Code

```text
/plugin install datasets-frontier-prefetch --marketplace Achillesfeel/Datasets-Frontier-Prefetch
```

Already using the earlier marketplace? Switch from the earlier `prefetch` plugin to `datasets-frontier-prefetch`. Keep only one enabled copy. The Python commands and job format are unchanged. Check the reported version in a fresh session. The active skill is `datasets-frontier-prefetch:datasets-frontier-prefetch`. You can also use the scripts directly from a checkout. This marketplace also lists `datasets-frontier-bare-agents`, so install that plugin from one marketplace only.

## Verify the release

Run `python -m pytest -q tests` from the repo with pytest installed. The tests use local fixtures. Check the skip summary for platform and model requirements.

**1.10.0** · [Skill](skills/datasets-frontier-prefetch/SKILL.md) · [Changelog](CHANGELOG.md) · [Earlier public source](https://github.com/Achillesfeel/prefetch/tree/aa5040fb8cb668f6bb3499e2491892052063fe65) · [MIT licence](LICENSE)
