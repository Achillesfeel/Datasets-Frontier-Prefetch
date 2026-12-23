<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/banner-dark.png">
  <img src=".github/assets/banner-light.png" alt="Datasets Frontier Prefetch" width="100%">
</picture>

# Datasets Frontier Prefetch

**Fetch first, then work. One command gathers what a job needs before it starts.**

An agent pays for its whole conversation again every time it stops to look something up. Prefetch does the looking first. It finds the code behind a job or a question, keeps the original file names and line numbers, and packs the evidence for a person or an agent. When a project changes, check a quote against the file on disk. The local scripts can do this without a paid model call.

[Install](#install-in-claude-code) · [Try the search](#try-the-search) · [Fetch a whole job](#fetch-a-whole-job) · [Keep a project in RAM](#keep-a-project-in-ram) · [Reproduce the numbers](benchmarks/README.md) · [Pair with Bare Agents](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents)

## Try the search

Get the code. You need Git and Python 3.10 or later.

```sh
git clone https://github.com/Achillesfeel/Datasets-Frontier-Prefetch.git
cd Datasets-Frontier-Prefetch
```

From that folder, run the example question against Prefetch itself. If `python` is not found, type `python3` in its place in every command on this page.

```sh
python -I -B skills/datasets-frontier-prefetch/scripts/meaning_packet.py --root skills/datasets-frontier-prefetch/scripts --report benchmarks/question.md --out-dir demo-packets --keywords-only --code-first --max-bytes 8000 --wide-bytes 24000
```

Expect exit 0 and one row with `"ok": true` and `"method": "keywords"`. Open `demo-packets/question.md`. The question in `benchmarks/question.md` is one plain sentence about rate limits, so look for the numbered code that handles one. For your own project, give its folder as `--root` and write your question in a Markdown file the same way. If the small packet misses the implementation, try `demo-packets/wide/question.md`. Both come from the same search. The run reads local files, makes no model call and leaves nothing running.

## Fetch a whole job

Write what you want in a line or two and name a function or a `path:line` if you know one. This asks for everything around the function that reads one GitHub endpoint and waits out a rate limit:

```sh
echo "Explain and test read_one() in prefetch.py" > demo-brief.md
python -I -B skills/datasets-frontier-prefetch/scripts/packet.py --root . --brief demo-brief.md --out demo-job.md --for job
```

Open `demo-job.md`. It holds the function, who uses it, what it calls, its tests, the docs that mention it, its recent history and how changes are written up here. Use `--for slice` for a small change that needs only the code, its users and its tests. On 48 past changes, with one changed line named, `--for job` held 74 of the 149 other files each change went on to touch, against 31 without it. [What it finds and misses](skills/datasets-frontier-prefetch/references/packets.md#everything-a-job-needs)

## Benchmark

Measured on version 1.9.0 and not run again since, so later speed-ups are not in it. Twelve questions about one fixed public project of 58 files, three runs per method. A hit means the packet included a preselected file, line number and exact source line.

| Method | Median for 12 questions | Hits at 8 kB | Hits at 24 kB |
|---|---:|---:|---:|
| Keywords only | **0.15 s** | 9/12 | 11/12 |
| Load the embedding model and index for each batch | 4.80 s | 9/12 | 11/12 |
| Reuse the live RAM index | 1.215 s | **10/12** | 11/12 |

On this small tree, keywords only was fastest: 0.15 s for 12 questions, with no model to install. The live RAM index took 5.53 s to open once on the test machine. After that, a batch took 1.215 s against 4.80 s when the model and index load each time. So it beats reloading from the second batch on. It found 10/12 lines at 8 kB against 9/12 for keywords, and the same 11/12 at 24 kB. A hit means the line was found, not that an answer is correct. [Method, hardware and raw results](benchmarks/README.md)

## Choose the shortest route

| When you need | Use |
|---|---|
| A known line or two | Read the file directly |
| Everything for a fix: code, callers, tests, docs, history | [One command before you start](skills/datasets-frontier-prefetch/references/packets.md#everything-a-job-needs) |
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

`open` can exit 0 without a held index, so check `held` and `live` in the status:

- **Both true:** run the block below. You can run new questions while the holder is up.
- **Either false:** run only the `close` command from the block below. Then search with the `--keywords-only` command in [Try the search](#try-the-search).

The lane is the `demo-lane` folder. The holder is the background process that keeps the index in RAM. `held` false means the lane has a count only, and `why_not_held` gives the reason. `live` false means the holder does not answer now. The GPU can unload between batches while the index stays in RAM.

```sh
python -I -B skills/datasets-frontier-prefetch/scripts/meaning_packet.py --root skills/datasets-frontier-prefetch/scripts --live-index demo-lane/index --report benchmarks/question.md --out-dir live-packets --code-first
python -I -B skills/datasets-frontier-prefetch/scripts/lane.py changed demo-lane
python -I -B skills/datasets-frontier-prefetch/scripts/lane.py close demo-lane
```

Close a lane you own even if a search fails. Expect `"state": "closed"` and, for a held lane, `"holder_stopped": true`. Read `demo-lane/CLOSE.md`. The disk index remains for reuse. Keep it private because it contains source text. [Refresh, compare and close](skills/datasets-frontier-prefetch/references/live-directory.md)

Search can miss an edit that keeps a file's size and time. To check a quote against the file on disk now, run this while the lane is open:

```sh
python -I -B skills/datasets-frontier-prefetch/scripts/bridge.py demo-lane/index confirm PATH LINE "the quoted words"
```

`CONFIRMED on that exact line` means the words are there. `NOT CONFIRMED` prints the lines that are. [Limits](skills/datasets-frontier-prefetch/references/live-directory.md#limits)

## Hand the work over

Group short questions from one project and give [Bare Agents](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents) the instructions that `questions.py pack` writes. In one live run, **three readers returned twelve quotes that matched the current source**. Judge the meaning separately. [Check the answers and retry only missing evidence](skills/datasets-frontier-prefetch/references/meaning-packets.md#grouped-questions)

Prefetch never launches those readers. Review each packet before sharing it. Exclusions check names and can miss sensitive text inside ordinary files.

## Install in Claude Code

```text
/plugin install datasets-frontier-prefetch --marketplace Achillesfeel/Datasets-Frontier-Prefetch
```

This needs Claude Code 2.1.275 or later. On an older version, run `/plugin marketplace add Achillesfeel/Datasets-Frontier-Prefetch` and then `/plugin install datasets-frontier-prefetch@datasets-frontier-prefetch`.

Then ask Claude a question about your code. Example: `Use the datasets-frontier-prefetch skill to find where a rate limit is handled.`

You can also use the scripts directly from a checkout. This marketplace also lists `datasets-frontier-bare-agents`, so install that plugin from one marketplace only.

Already using the earlier marketplace? Switch from the earlier `prefetch` plugin to `datasets-frontier-prefetch`. Keep only one enabled copy. The Python commands and job format are unchanged. Check the reported version in a fresh session. The active skill is `datasets-frontier-prefetch:datasets-frontier-prefetch`.

## Verify the release

Run `python -m pytest -q tests` from the repo with pytest installed. The tests use local fixtures. Check the skip summary for platform and model requirements.

**1.12.1** · [Skill](skills/datasets-frontier-prefetch/SKILL.md) · [Changelog](CHANGELOG.md) · [Earlier public source](https://github.com/Achillesfeel/prefetch/tree/aa5040fb8cb668f6bb3499e2491892052063fe65) · [MIT licence](LICENSE)
