---
name: datasets-frontier-prefetch
description: "Gather the files, code or GitHub data a job needs before work starts. Use to find the code behind a bug, pack known files, understand a folder, count a big tree, recheck a finding or prepare evidence for a checked patch. Also use for repeat searches of one tree, commit subjects in a local clone, or three or more GitHub reads. Skip it for one or two known reads, writing or step-by-step debugging. It prepares evidence and never starts agents."
---

# Prefetch

Gather evidence first. A mention of this skill approves no launch, spending, sharing or edits.

Why: a tool-using chat pays for its whole context again on every turn, so a job costs its turns times its context. Reading done by a script first costs no turns.

## Choose

- Read one or two known places directly.
- Pack whole known files with [`job_packet.py`](references/job-packets.md).
- Pack places named in a brief with [`packet.py`](references/packets.md).
- Find unnamed code with `meaning_packet.py --code-first`.
- Group code questions with `questions.py pack`, then run `questions.py check` on the answers. See [grouped questions](references/meaning-packets.md#grouped-questions).
- Survey a folder with [`folder_packet.py`](references/full-guide.md#folder-packet).
- Count a big tree with `count.py build`, then `count.py report`. See [live directory](references/live-directory.md) for the arguments. The report also says which files have a copy. While it prints `unverified` or a `still to hash` above 0, report copy status as unverified.
- For repeat searches, use a lane. Read [live directory](references/live-directory.md) first.
  - Run `lane.py open` to open a reusable index kept in memory (RAM). The index and the GPU are local and free, so no approval is needed.
  - Keep one lane per tree. Give its `LANE/index` path to every chat that searches the tree, because each extra copy takes RAM.
  - Run `lane.py status`. Use the index only when `held` is true and `live` is true. With `held` false the lane has a count only.
  - Add `--live-index LANE/index` to the `meaning_packet.py` command and leave out `--keywords-only`, `--model-dir`, `--device`, `--batch` and `--vector-cache`. The holder uses its own model, so the command is refused with any of them.
  - Close it with `lane.py close` when the last search is done. That frees the RAM.
- Use `bridge.py confirm` to re-read the cited file on disk. The search index can miss edits preserving both size and modified time. A holder is the process `lane.py open` starts. One left running since before an upgrade of this skill still runs the old code, so restart it before relying on its confirmations: run `lane.py close`, then `lane.py open` on a new lane directory. If another chat opened it, ask the user first.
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
- Check `ran_on` in the output. With no GPU it uses the processor. With no local model it uses keywords alone and says so in `note`.
- Add `--keywords-only` for a few quick questions about a small tree, where loading the model takes longer than the search.

## Produce a checked patch

- Use `workflow.py` from a copy of [Bare Agents](https://github.com/Achillesfeel/Datasets-Frontier-Bare-Agents) already installed on this machine. If there is none, stop and ask the user to install it. It calls `job_packet.py` automatically, so leave `job_packet.py` to it for this job.
- Run `plan` first. Execution needs explicit approval for data, model and spend.
- Proposals go to a new folder. Applying one needs separate approval.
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
