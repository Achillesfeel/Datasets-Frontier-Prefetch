---
name: datasets-frontier-prefetch
description: "Fetch everything a job will need before work starts, in one command: the code, who uses it, its tests, docs and recent history. Use before a fix, a review or a brief for an agent, to find the code behind a bug, pack known files, understand a folder, count a big tree, recheck a finding or prepare evidence for a checked patch. Also use for repeat searches of one tree, commit subjects in a local clone, or three or more GitHub reads. Skip it for one or two known reads, writing or step-by-step debugging. It prepares evidence and never starts agents."
---

# Prefetch

Fetch first, then work. A mention of this skill approves no launch, spending, sharing or edits.

Why: a tool-using chat pays for its whole context again on every turn, so a job costs its turns times its context. Reading done by a script first costs no turns.

## Fetch for every step at once

Before the first edit, think through the steps you can already see coming: fix it, test it, try to break it, check the history, correct the docs, write it up. Fetch for all of them now, so the work never stops to go looking.

```sh
python -I -B "scripts/packet.py" --root project --brief "WORK/brief.md" --out "WORK/PREFETCH.md" --for job
```

- Run it from this skill folder. `project` is the full path of the project and `WORK` a private folder outside it.
- The brief is a line or two in plain words. Name a `path:line` or a function if you know one: it makes the biggest difference. If you know neither, say what goes wrong, in the code's own words where you can, and the code is searched for.
- `--for job` fetches the whole function, who uses it, what it calls and reads, the same lines in other files, its tests, the files that change with it, the docs that mention it, its history and how changes are written up here.
- `--for slice` is for a small, targeted change that needs only a builder and a reviewer. It leaves out docs, history and write-up.
- It looks two weeks back and widens only until it finds a change to that code. Its row says how far it looked.
- Read `PREFETCH.md`, then start. `PREFETCH.wide.md` is there when anything had to be left out. If the row has a `note`, the file at that name is not shown to be this packet's wider packet (for example one an earlier version wrote): do not read it as this packet's. Open a file only for what both lack.
- When an agent answers `needs_context`, run it once more with `--missing-from ANSWER.md`, the answer as its run saved it. What the agent asked for is added. An answer whose last run failed, or a recovered object that run did not accept, is refused. An edit after the run is caught when the run recorded the answer's digest; for an older run only its name, and its length where recorded, are compared, and a matching length proves nothing about the content.

You judge the size of the job. If a slice turns out to touch more, fetch again with `--for job`. It takes about a second. [What it finds and misses](references/packets.md#everything-a-job-needs)

## Choose

- Read one or two known places directly.
- Pack whole known files with [`job_packet.py`](references/job-packets.md).
- Pack only the places a brief names with [`packet.py`](references/packets.md), without `--for`.
- Find unnamed code for several reports at once with `meaning_packet.py --code-first`. For one job, `packet.py --for` searches by itself.
- Group code questions with `questions.py pack`, then run `questions.py check` on the answers. See [grouped questions](references/meaning-packets.md#grouped-questions).
- Survey a folder with [`folder_packet.py`](references/full-guide.md#folder-packet).
- Count a big tree with `count.py build`, then `count.py report`. See [live directory](references/live-directory.md) for the arguments. The report also says which files have a copy. While it prints `unverified` or a `still to hash` above 0, report copy status as unverified.
- For repeat searches, use a lane. Read [live directory](references/live-directory.md) first.
  - Run `lane.py open` to open a reusable index kept in memory (RAM). The index and the GPU are local and free, so no approval is needed.
  - Keep one lane per tree, unless another chat's holder is out of date (see `bridge.py confirm` below). Give its `LANE/index` path to every chat that searches the tree, because each extra copy takes RAM.
  - Run `lane.py status`. Use the index only when `held` is true and `live` is true. With `held` false the lane has a count only.
  - Add `--live-index LANE/index` to the `meaning_packet.py` command and leave out `--keywords-only`, `--model-dir`, `--device`, `--batch` and `--vector-cache`. The holder uses its own model, so the command is refused with any of them.
  - Close it with `lane.py close` when the last search is done. That frees the RAM.
- Use `bridge.py confirm` to re-read the cited file on disk. The search index can miss edits preserving both size and modified time. A holder is the process `lane.py open` starts. One left running since before an upgrade of this skill still runs the old code, so restart it before relying on its confirmations: run `lane.py close`, then `lane.py open` on a new lane directory. If `close` exits 3 and names an earlier version, follow the steps it gives. If another chat opened it, leave it running, open a new lane directory of your own and say that the old one is out of date.
- Before a long index on a new machine, time it with [`index.py tune`](references/live-directory.md#tune-the-index).
- Use [local Git](references/local-git.md) for commit subjects in a clone.
- Batch three or more [GitHub reads](references/github-reads.md) with `prefetch.py`. Run the batch directly. If every row fails, stop and run `gh auth status` to check for a login error before retrying.

## Run

The commands below are examples. Run them with this skill folder as the current folder, so `scripts/` is found. Replace `project`, `files.json`, `reports`, `packets` and `job` with full paths of your own.

```sh
python -I -B "scripts/job_packet.py" --root project --files files.json --out job
python -I -B "scripts/meaning_packet.py" --root project --reports-dir reports --out-dir packets --code-first --max-bytes 8000 --wide-bytes 24000
```

For `job_packet.py`:

- List project-relative paths in `files.json`, for example `["src/main.py"]`.
- Name a new `job` folder outside the project. The command refuses an existing one.

For `meaning_packet.py`:

- Use one Markdown file per question in `reports/`.
- Each `reports/NAME.md` gives `packets/NAME.md` and `packets/wide/NAME.md`.
- Read `packets/NAME.md` first. Use the wide packet only when evidence is missing.
- It searches by meaning on the graphics card (GPU) and by keywords, then merges the two. `--device auto` is the default. It times each device once and uses the fastest.
- Run heavy text ranking on the GPU, not the processor (CPU). Tests show it 9 to 27 times faster.
- While another program keeps an NVIDIA card busy, such as a game, a run leaves the card alone, uses the processor and says so in `note`. Set `PREFETCH_DEVICE=dml:1` (the name it gives) to use the card anyway, or `cpu` to stay off it.
- Check `ran_on` in the output. With no GPU it uses the processor. With no local model it uses keywords alone and says so in `note`.
- Add `--keywords-only` for a few quick questions about a small tree, where loading the model takes longer than the search.

## Produce a checked patch

- Use `workflow.py` from a copy of [Bare Agents](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents) already installed on this machine. If there is none, stop and ask the user to install it. It calls `job_packet.py` automatically, so leave `job_packet.py` to it for this job.
- For a small, targeted change use its `build-review` or `read-write` pair. Name the packet from `packet.py --for slice` in the job's `context` key, so both agents see the callers and tests. For a bigger job use `--for job` and one of its longer recipes.
- Run `plan` first. Execution needs explicit approval for data, model and spend.
- Proposals go to a new folder. Apply one without asking when the user asked for the change to be made, the check passes and it can be undone, as in a clean Git tree. Otherwise ask first, and always ask when it deletes a file or touches client or private data. Then say what changed.
- Use only checks the user named or that already exist in the project unchanged by the proposal. A check that executes the proposed code runs in a copy outside the project. If you cannot do that, stop and ask the user.

## Check

- Confirm each packet covers the task: for each question in the task, name the packet lines that answer it. A question with no lines is a gap to fill or report.
- Remove private material from the packet output, not from the project. For a `job_packet.py` packet, take the file off `files.json` and rebuild into a new folder, so the manifest still matches. For other packets, edit the packet file. [Secret screening](references/packets.md) checks names, not contents, so read each packet for keys, tokens and personal data.
- If you report a cost, copy it from a receipt. If there is no receipt, say the cost is unknown.
- Check each quote against the current file on disk, with `bridge.py confirm` or by opening the file. Then, for a claim about what the code does, run an existing test or command that exercises it and report the result. If none exists, report the behaviour as untested.
- Before calling anything missing, say where you looked. Read every page of a listing, every branch and a packet's last line. See [GitHub reads](references/github-reads.md#before-calling-anything-missing).
- Read errors before retrying.
- Ask only for missing facts that block the job.

See the [full guide](references/full-guide.md) for setup and limits.
