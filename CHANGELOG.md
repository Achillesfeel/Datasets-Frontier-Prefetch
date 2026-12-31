# Changelog

## 1.15.4

- `questions.py check` says how it matched the answers. `receipts` in its result starts with `digests`, `name only` or `mixed`, and the last two are also printed on standard error. The route is now chosen for each batch, so a job begun with an earlier launcher stays readable after one batch is run again with Bare Agents 2.8.13. Bare Agents 2.8.13 is the first release that writes the digests. Earlier receipts are read as before. **Behaviour to know:** receipts from Bare Agents 2.8.13 name the folder the run used, so `check` refuses a job folder that was moved or copied after its run. Run `check` before moving a job folder.
- `holder.py keep` starts its worker with `-B`, so a held lane no longer writes `__pycache__` into the skill folder.
- The guides carry again what the 1.15.2 rewrite dropped: fetch first, then work, and why; run heavy text ranking on the GPU; opening a lane needs no approval; keep one lane per tree and open your own when another chat's holder is out of date; stop and check the login when every GitHub row fails; drop an answer whose quote does not match; stop after one wider packet; ask the user to install Bare Agents when it is missing.
- The whole-file guide says that a hand-picked list cannot answer a coverage or caller question it leaves the tests out of, what deleting the `src/` copies gives up, and that editing `packet.md` breaks its manifest digest.
- A test now pins the key lesson lines of the skill page and guides, so a rewrite that drops one fails.
- The skill page says to give a one-shot run a folder that holds only packets, because the brief and the wider packet sit beside `PREFETCH.md`.

## 1.15.3

- Keep grouped check output in the private job folder. Clarify refresh timing and the limits of the historical reader comparison.

## 1.15.2

- Resolve Claude Code resources from the active skill folder. Separate one-shot receipt checks, grouped retries and checked patch workflows. Keep the receipt clarification from #25.
- Document private lane ownership and the difference between a saved index, a live holder and a confirmed source line. The retrieval algorithms are unchanged.
- Add the [development history](docs/HISTORY.md) and routes to the shared data and offline checks.

## 1.15.1

- The guide explains when to use a runner answer for one wider packet. Keep the answer in its run folder and check the latest matching receipt for a successful run and an accepted `needs_context` contract.

## 1.15.0

The checks found after 1.14.0 (merged 28 Dec 2026, reviewed for dangerous absolutes on 29 Dec: none found; each change narrows what the scripts may do).

- `lane.py open` and `close` hold `open.lock`; a lane reopened meanwhile, or a folder that cannot be locked, is refused.
- `lane.py status`, `check` and `changed` ask only this lane's own holder (same root, same open word); `status` gains `notice`. `open` counts its holder as ready only when the notice is this open's own.
- `packet.py` replaces or removes `NAME.wide.md` only when its second line names this packet. `--missing-from` widens only from a `needs_context` answer whose run passed, or one a person wrote strictly.
- `holder.py` clears only its own old notice drafts.
- `questions.py check` picks each batch's answer by its receipt and verifies the prompt, name, bytes and digest.
- `bridge.live_lock` is a plain function, so Bare Agents can load `bridge.py` in-process.
- Fixes for other Windows spellings of a file, paths compared as text, CRLF companions, damaged old receipts, packet names typed in another case, and four slow paths. Wording repairs across the guides.

## 1.14.1

- The skill page: a checked patch that deletes a file now waits for the user's yes, even when the user asked for the change and the check passes. Cameron, 29 Dec 2026: small edits while building are the agent's call; deleting never is.

## 1.14.0

- **Behaviour change:** `lane.py close --page` refuses a page inside the project, and refuses to replace any file that is not an earlier closing page of the same project. It used to write over whatever was there. A lane that is itself inside the project keeps its `CLOSE.md`. A file that comes or changes at the page's place while the holder is stopping is refused after the stop, and the lane stays open.
- **Behaviour change:** `lane.py close` stops only the holder that its own `open` started. `open` records a word for the open, and the computer and login it ran on. The holder publishes the word in `LIVE.json`. A close from another computer or login is refused with exit 3, and nothing is stopped or written.
- **Behaviour change:** a held lane opened by 1.13.2 or earlier is not stopped by `close`. It exits 3 and gives the steps: on the computer and login that opened it, stop the holder with `bridge.py`, confirm that the right holder has ended and that `LIVE.json` is gone, then run `close --holder-ended`. A script that closes such a lane with a plain `close` now fails.
- New flag `lane.py close --holder-ended`: your own word that the holder has ended, for a held lane with no notice left whose holder `close` cannot check. Give it only after you have confirmed that yourself. It asks nothing of a holder and ends no process. `holder_stopped` is `null` when the stop rests on your word alone.
- **Behaviour change:** `close` clears a holder's `LIVE.json` only when the notice carries its own open's word. Any other notice, a damaged one included, is kept and named. This narrows the rule 1.13.1 brought in.
- **Behaviour change:** a holder that cannot lock `LIVE.lock` beside its notice does not start, so a held lane on a drive without file locks gets no holder. A keeper process that cannot be seen, or a notice that appears while a lane is being closed, keeps the lane open: exit 7, or exit 3 when no notice is left and the lane names no holder process.
- When the holder has not stopped, `close` says which wait ran out and for how long: the notice (60 seconds) or the keeper (5 seconds). That error has the new fields `state`, `wait`, `waited_seconds` and `wait_limit_seconds`. Exit 7 with `state` `closed` says not to close the lane again.
- The guides say to read `state` before closing a lane again, and what to do with a lane an earlier version opened.

## 1.13.2

- New benchmark: `benchmarks/replay.py` replays past commits of your own and counts how many of the files each one touched were in the packet. It starts no agents.
- A test now checks every local link in the guides. No link was broken. No script in the skill changed.

## 1.13.1

- **Behaviour change:** `lane.py close` clears the `LIVE.json` of a holder it can confirm has ended, and closes the lane. It used to stop with exit 7 and ask for the file to be removed by hand. It checks that the file is still the ended holder's before it removes it. Close a lane on the computer that opened it.
- The skill page says when a checked patch may be applied without asking: the user asked for the change to be made, the check passes, it can be undone and it touches no client or private data.
- When another chat's holder is out of date, the guides say to open a lane of your own and leave that one running.
- When something is missing from the repository a task names, the GitHub guide says to report that and then look in the owner's public repositories and any private one the task covers.

## 1.13.0

- **New: `index.py tune`** times three token limits and four budgets on your own project and names the fastest for this machine.
- The guides again explain batch sizes, card memory, index budgets, `--threads`, `--readers`, `--meter`, `--card-timeout`, `--count`, `--ram-mb`, `--limit` and `--top`. The options always worked, but 1.9.0 dropped the pages' advice on them.
- The full guide again shows how to run one reader without Bare Agents, how to size a packet in tokens and how to work in two passes.
- The live directory page again covers working a lane in two grabs, checking from a second login and what the closing page holds.
- 251 test files are now 16: one for each script and one for the rules they share. 17 tests that only checked other tests are gone.
- The README and the benchmark page are shorter. Older entries here now link to their full lists of small fixes.

## 1.12.2

- **Behaviour change:** `index.py build` (exit 3) and the live index's refresh refuse a project in which they find no text file at all, and keep the index. A drive that was not plugged in used to empty the index's file list, and the build exited 0.
- **Behaviour change:** with `--device auto`, a run leaves an NVIDIA card alone while another program keeps it 40% busy or more, such as a game. It uses the processor and says so. The new variable `PREFETCH_DEVICE` decides it for every script: a card's name, or `cpu`.
- A graphics card that failed once is tried again after a day. It used to be left out until `--probe`.
- A live index chooses its device again each time it loads the model.

## 1.12.1

- Every page now covers `packet.py --for slice` and `--for job`: the README, the full guide, the packet, whole-file, meaning and local Git pages, and the plugin description. 1.12.0 described them on the skill page and one reference page only. No script changed.

## 1.12.0

- **New: `packet.py --for slice` and `--for job`** fetch what every step of a job needs before it starts. A slice gets the whole function, who uses it, what it calls and reads, the same lines in other files and its tests. A job also gets the files that change with it, the docs that mention it, its history and how changes are written up. The brief may name a line, a function or nothing at all. On 48 past commits, with one changed line named, the packet held 74 of the 149 other files the change touched, against 31 without `--for`.
- **New: a wider packet in the same run**, `NAME.wide.md`, when anything was left out. `--missing-from ANSWER` builds one more from what an agent said was missing.
- The skill opens with "Fetch first, then work" again, and with this command.
- `bridge.py ask` no longer returns an empty packet with no reason. When the best match is larger than `--max-bytes`, the lines around its best line are kept, with their true numbers. When not one line of any match fits, the packet says so and the reply has `"over_limit": true`. Answers that already held code are unchanged.

## 1.11.4

- The full guide now says what a packet saves over an agent that searches for itself, measured on the same 12 jobs. No script changed.

## 1.11.3

- **Behaviour change:** `job_packet.py` refuses a source file that holds a lone CR, U+0085, U+2028, U+2029 or a bidi control (U+202A to U+202E, U+2066 to U+2069), because these can show a forged file header or forged numbered lines in packet.md. The error names the character. From 1.10.0 such files were accepted.
- **Behaviour change:** `lane.py changed` exits 7 with an error, instead of listing files as deleted, when the root is gone or cannot be listed, or when a folder that cannot be listed held files counted at open. `close` still stops the holder and closes the lane, writes a page that says nothing was compared, and exits 7 with counts null.
- **Behaviour change:** `folder_packet.py` puts each file's text inside a code fence, so a line in a file cannot pass for a packet heading, and it carries on past a file too big for the remaining room instead of stopping there.
- **Behaviour change:** `lane.py close` writes its page only once the holder is confirmed stopped. A close that fails earlier leaves any earlier page as it was.
- On Windows, stopping a holder no longer ends an unrelated process whose parent's id was used before by a holder child.
- The guides, README, benchmark page and earlier change notes were corrected against the code, mostly missing steps, limits and stop conditions.
- [87 smaller fixes](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/759cb3079c9d4ded275829e9aa9355999ff26b25/CHANGELOG.md#1113). They have been run on Windows only.

## 1.11.2

- The example search now uses the graphics card by default. Earlier examples carried `--keywords-only`, which skips it. The scripts are unchanged: `--device auto` still picks the fastest device and falls back to the processor or to keywords.
- The skill page says again to run text ranking on the GPU.
- Opening a RAM index and using the GPU no longer ask for approval. Both are local. `--reserve`, which also keeps the computer awake, still does.
- Chats that search one tree are told to share one lane and close it after, which saves RAM.

## 1.11.1

- After updating: vector caches for models with other files beside them are rebuilt once, so the first run that uses such a cache embeds everything again and takes longer.
- On Windows, the holder's token in LIVE.json is protected only by the index folder's access rights, so keep the index where other users cannot read it. The help text now says so.
- When the prefetch holder is running but does not answer in time, bridge.py now prints "live": true and "busy": true with a note to ask again, still with exit code 3, instead of saying the directory is not live.
- If `lane.py open` is killed while it waits for the holder, `status` now shows the lane as "opening". `close` then stops the holder and closes the lane.
- In `lane.py check`, a line over 64Mi (67,108,864) characters now refuses only the findings next to it, not every finding in that file.
- If an index build fails partway, for example because the disk is full, it now prints one line saying what failed and that the finished part is saved, and exits with code 1 instead of showing a command-line usage error.
- `questions.py check` now accepts untouched packets containing a lone carriage return that were packed by an older release, and if a packet still does not match it tells you to pack it again.
- [64 smaller fixes](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/759cb3079c9d4ded275829e9aa9355999ff26b25/CHANGELOG.md#1111).

## 1.11.0

- **Behaviour change:** only one process can write an index folder at a time. A second writer stops with "FOLDER is being written by another process; wait for it to end or use another folder" and exit code 1; it no longer overwrites shards or the manifest. The lock is on a new empty `writer.lock` file in the folder. The system releases it when the writer ends, so a `writer.lock` left after a crash does not block the next build and need not be deleted.
- **Behaviour change:** `index.py build` now refuses with exit code 3, naming the paths, when a folder under ROOT cannot be listed or a file cannot be measured, instead of silently removing those files from the index.
- **Behaviour change:** `count.py report` groups by folder only, so the keys and numbers in `report.json` change. Do not compare a report made before 1.11.0 with a new one. Files at the top of the tree are under `.`. Before, at `--depth 2`, a file such as `src/a.py` had a row of its own, so two identical files in one folder were counted under "copy also outside" instead of "copy inside".
- **Behaviour change:** `packet.py --list-file` exits 2 before writing anything when two briefs would write one packet, and names both. The second used to replace the first while both rows said `ok`.
- `lane.py changed --no-refresh` lists the changes without asking the holder to re-read the edited files first. With 200 edited files the refresh was 1.9 of 1.97 seconds. The default is unchanged.
- **Behaviour change:** a quote that is part of a comma number is never confirmed. `12` and `500` used to pass against `12,500`. A list written without spaces, such as `80,443`, looks the same, so quote it whole.
- **Behaviour change:** `count.py build` counts online-only OneDrive, Dropbox and iCloud files with their size and never opens them, because a read downloads them. It says how many were left unchecked. On Linux it does not walk `/proc` or `/sys` unless one is the root itself.
- 169 more faults fixed in the code, the guides, the way Prefetch works with Bare Agents, and Linux and macOS support. Each code fix has a test that failed before it. The Linux and macOS fixes were simulated on Windows and never run on Linux or macOS.
- [All 140 smaller fixes](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/759cb3079c9d4ded275829e9aa9355999ff26b25/CHANGELOG.md#1110).

## 1.10.0

- Number packet lines as git does: a form feed, `\x1c` to `\x1e`, `\x85`, U+2028 or U+2029 inside a line no longer shifts later line numbers. Packets, the grouped check and the live index now agree. A file that ends lines with a lone CR is one line.
- A report that matches no keyword in the project gets a `no_match` row and no packet, with or without `--code-first`. It used to get an ordinary packet of unrelated code.
- Fill a packet's left-over space with later ranked chunks that fit. On 24 fixed questions the target line was in 13, 19 and 22 of 24 packets at 4,000, 8,000 and 24,000 bytes. Before this change it was in 12, 18 and 22, so the gain is one packet at each of the two smaller sizes and none at the largest. The 24 questions are not in this repository, whose benchmark has twelve, so the figures cannot be rerun from it.
- `questions.py check` gives `non_code_citation` and exit 1 when a quote is a test, manual, comment or docstring line. `#` counts as a comment only in hash-comment languages. A quoted line over 240 characters can be checked.
- The live index: `/refresh` waits for a running refresh and then runs its own. A failed automatic refresh no longer ends the holder's background threads, and status shows `keeper_error` and `last_refresh_age_seconds`. A second re-index of one file adds no duplicate rows. Refresh skips `.git`, `node_modules` and the other skipped folders instead of walking them. `lane.py close` no longer re-embeds before stopping.
- `prefetch.py` refuses `{owner}`-style placeholders before `gh` runs, and its default overall deadline is 110 seconds so it ends inside a 120 second tool limit.
- `lane.py open` that gives up on the holder, or is interrupted, now stops the holder itself and not only its `keep` parent. `why_not_held` says it was stopped only when every process is confirmed gone, and names any that is not.
- A kill while the index is being saved no longer leaves a file marked done without its vectors: `manifest.json` is written before `files.jsonl`. Loading an index already damaged this way drops those records so the files are indexed again, and a leftover shard file no longer blocks a reserved holder from saving.
- After a failed manifest write, the save step writes the manifest again before the next batch of file records. A batch of 200 could reach `files.jsonl` before its shard was listed, and those files were then indexed again.
- Meaning packets show each source line once, with or without `--code-first`. Overlapping chunks used to repeat their 10 shared lines, and the freed space now goes to later ranked chunks, from the local ranking and from `--live-index` alike.
- When a GitHub rate limit is spent, `prefetch.py` asks `gh` for the reset time and shares the answer across workers. After three lookups that fail or show nothing spent, it stops asking. It waits only if the reset fits inside `--deadline`. Otherwise it stops at once, names the reset time in UTC and marks rows still queued `Not requested.` A secondary limit waits 60 seconds once if that fits. A spent search limit does not stop ordinary reads. Before this release it slept 2, 4 and 8 seconds on every read.
- `meaning_packet.py` no longer embeds the project for a report that cannot get a packet (empty, protected output or too long). New opt-in `--vector-cache DIR` keeps vectors between one-off runs and embeds only new, changed or moved chunks. An empty `DIR`, or one inside the project, is refused with exit 2. In a measured second run it embedded 2 texts in place of 372 and wrote identical packets.
- A small reindex no longer copies the whole vector matrix while holding the lock: the array keeps spare rows and grows outside the lock. Once 16 shards of fewer than 2,048 rows each stand at the end of the index, they are merged into larger ones, so repeated small reindexes stop piling up shard files. The new shards and the manifest are flushed to the disk before the old files are removed.
- `prefetch.py --paginate` without `--jq` returns object pages, such as `actions/runs`, as a list of pages even when there is only one. One page used to come back as a bare object.
- The GitHub guide runs a batch directly. The separate login check and two trial reads before it are gone.
- The full guide's GitHub example reads pull request states, and points to local Git for commit metadata already in a clone.
- A review of every function, one builder and one reviewer for each finding, fixed 86 faults. Each code fix has a test that failed before it.
- [All 86 smaller fixes](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch/blob/759cb3079c9d4ded275829e9aa9355999ff26b25/CHANGELOG.md#1100).

## 1.9.2

- Check quotes against the file on disk even when an edit keeps its size and timestamp. Search still uses the index.
- Batch compatible live searches and reuse keyword counts in RAM. Reject invalid startup inputs before repeatedly restarting the holder.
- Check grouped answers against the generated input, instructions and receipts. Accept UTF-8 and BOM-marked UTF-16 retry files.

## 1.9.1

Use `datasets-frontier-prefetch` for the plugin and its skill. Repository links, examples and checks now use the Datasets Frontier names. Existing Python file names and job fields still work.

The live holder detects an edit by file size and modified time. After an edit that keeps both, `bridge.py confirm` can still confirm the old text. Read the file itself, or open a new lane to re-index. The guides now describe this limit and the count-only, held and live lane states.

## 1.9.0

First release in [Datasets-Frontier-Prefetch](https://github.com/Achillesfeel/Datasets-Frontier-Prefetch). The public predecessor ended at [1.7.0](https://github.com/Achillesfeel/prefetch/tree/aa5040fb8cb668f6bb3499e2491892052063fe65). The MIT licence and command names carry over.

- Fetch narrow and wide packets from one ranking. Group independent questions and check exact quotes against the current project.
- Reuse a live index across batches with `--live-index`. Check the root before work, persist removals and release the GPU when idle.
- Compare all findings, including multiple quotations on one line. A Windows close waits for the holder to release its log.
- Verify copy counts, handle incomplete hashing and report exclusions.
- Prepare whole files with a manifest for Bare Agents. Add a reproducible twelve-question benchmark.

## 1.0.0 to 1.7.0

These came out under the earlier `prefetch` name. [Their changelog](https://github.com/Achillesfeel/prefetch/blob/aa5040fb8cb668f6bb3499e2491892052063fe65/CHANGELOG.md).
