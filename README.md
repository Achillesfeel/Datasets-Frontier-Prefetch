<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/banner-dark.png">
  <img src=".github/assets/banner-light.png" alt="Datasets Frontier Prefetch" width="100%">
</picture>

# Datasets Frontier Prefetch

**Fetch first, then work. One command gathers what a job needs before it starts.**

An agent pays for its whole conversation again every time it stops to look something up. Prefetch does the looking first. It finds the code behind a job or a question, keeps the original file names and line numbers, and packs the evidence for a person or an agent. The scripts run on your machine and make no paid model calls.

[Install](#install-in-claude-code) · [Fetch a whole job](#fetch-a-whole-job) · [Search by question](#search-by-question) · [Choose a route](#choose-the-shortest-route) · [Keep a project in RAM](#keep-a-project-in-ram) · [Pair with Bare Agents](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents)

## Install in Claude Code

```text
/plugin install datasets-frontier-prefetch --marketplace Achillesfeel/Datasets-Frontier-Prefetch
```

This needs Claude Code 2.1.275 or later. On an older version, run `/plugin marketplace add Achillesfeel/Datasets-Frontier-Prefetch` and then `/plugin install datasets-frontier-prefetch@datasets-frontier-prefetch`.

Then ask Claude about your code, for example: `Use the datasets-frontier-prefetch skill to find where a rate limit is handled.`

- This marketplace also lists `datasets-frontier-bare-agents`. Install each plugin from one marketplace only.
- If you have the earlier `prefetch` plugin, switch to this one and keep only one enabled. The commands and job format are the same.

## Use it without the plugin

You need Git and Python 3.10 or later. If `python` is not found, type `python3` in every command on this page.

```sh
git clone https://github.com/Achillesfeel/Datasets-Frontier-Prefetch.git
cd Datasets-Frontier-Prefetch
```

Run the examples below from that folder. For your own project, give its folder as `--root`.

### Fetch a whole job

Write what you want in a line or two, and name a function or a `path:line` if you know one:

```sh
echo "Explain and test read_one() in prefetch.py" > demo-brief.md
python -I -B skills/datasets-frontier-prefetch/scripts/packet.py --root . --brief demo-brief.md --out demo-job.md --for job
```

Open `demo-job.md`. It holds the function, who uses it, what it calls, its tests, the docs that mention it, its recent history and how changes are written up here. For a small change, `--for slice` fetches only the code, its users and its tests.

On 48 past changes, with one changed line named, `--for job` held 74 of the 149 other files each change went on to touch, against 31 without it. [What it finds and misses](skills/datasets-frontier-prefetch/references/packets.md#everything-a-job-needs)

### Search by question

When you don't know which file to name, ask in plain words:

```sh
python -I -B skills/datasets-frontier-prefetch/scripts/meaning_packet.py --root skills/datasets-frontier-prefetch/scripts --report benchmarks/question.md --out-dir demo-packets --keywords-only --code-first --max-bytes 8000 --wide-bytes 24000
```

Expect one row with `"ok": true` and `"method": "keywords"`. The question in `benchmarks/question.md` is about rate limits, so look in `demo-packets/question.md` for the numbered code that handles one. If the small packet misses it, open `demo-packets/wide/question.md`. Both come from the same search.

Keywords need no model. On twelve test questions, the small packet held the right line for 9 and the wide one for 11. [Method and results](benchmarks/README.md)

## Choose the shortest route

| When you need | Use |
|---|---|
| A known line or two | Read the file directly |
| Everything for a fix: code, callers, tests, docs, history | [One command before you start](skills/datasets-frontier-prefetch/references/packets.md#everything-a-job-needs) |
| A file mentioned in a brief | [Code packet](skills/datasets-frontier-prefetch/references/packets.md) |
| A complete set of files for a patch | [Whole files and a hash manifest](skills/datasets-frontier-prefetch/references/job-packets.md) |
| Relevant code without knowing file names | [Meaning packets](skills/datasets-frontier-prefetch/references/meaning-packets.md) |
| Many searches of one project | [An index kept in RAM](#keep-a-project-in-ram) |
| A large tree and its likely copies | [Count and inspect the gaps](skills/datasets-frontier-prefetch/references/live-directory.md#count-first) |
| Several independent GitHub reads | [Batch read-only requests](skills/datasets-frontier-prefetch/references/github-reads.md) |
| Commit subjects already on disk | [Local Git](skills/datasets-frontier-prefetch/references/local-git.md) |
| Short questions answered by several agents | [Grouped questions](skills/datasets-frontier-prefetch/references/meaning-packets.md#grouped-questions) for [Bare Agents](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents) |

Prefetch never launches an agent. Read each packet before you share it: exclusions check file names, so they can miss sensitive text inside an ordinary file.

## Keep a project in RAM

For repeat searches of one project, a lane keeps its index in RAM. Install the [optional local model and runtime](skills/datasets-frontier-prefetch/references/meaning-packets.md#add-meaning-ranking) first and put its folder in place of `MODEL`. Keep the lane folder outside the project it indexes.

```sh
python -I -B skills/datasets-frontier-prefetch/scripts/lane.py open skills/datasets-frontier-prefetch/scripts demo-lane --model MODEL --gpu-idle 30
python -I -B skills/datasets-frontier-prefetch/scripts/lane.py status demo-lane
```

`open` can exit 0 without an index in RAM, so check the status. Search only when `held` and `live` are both true. If either is false, close the lane and use the keyword search above. `why_not_held` gives the reason.

```sh
python -I -B skills/datasets-frontier-prefetch/scripts/meaning_packet.py --root skills/datasets-frontier-prefetch/scripts --live-index demo-lane/index --report benchmarks/question.md --out-dir live-packets --code-first
python -I -B skills/datasets-frontier-prefetch/scripts/bridge.py demo-lane/index confirm PATH LINE "the quoted words"
python -I -B skills/datasets-frontier-prefetch/scripts/lane.py changed demo-lane
python -I -B skills/datasets-frontier-prefetch/scripts/lane.py close demo-lane
```

- `confirm` checks a quote against the file on disk now. Search alone can miss an edit that keeps a file's size and time.
- `changed` lists the files that changed since the lane opened.
- `close` frees the RAM. Run it even if a search failed. The index on disk stays for reuse and holds source text, so keep it private.

[Refresh, compare, close and limits](skills/datasets-frontier-prefetch/references/live-directory.md)

## Run the tests

```sh
python -m pip install pytest numpy
python -m pytest -q -rs tests
```

There is one test file for each script, and one each for shared rules, the replay benchmark and the links in the guides. They work offline. `-rs` lists each skipped test and why, such as a check that needs Linux.

**1.13.2** · [Skill](skills/datasets-frontier-prefetch/SKILL.md) · [Full guide](skills/datasets-frontier-prefetch/references/full-guide.md) · [Changelog](CHANGELOG.md) · [MIT licence](LICENSE)
