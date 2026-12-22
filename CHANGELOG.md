# Changelog

## 1.10.0

- Number packet lines as git does: a form feed, `\x1c` to `\x1e`, `\x85`, U+2028 or U+2029 inside a line no longer shifts later line numbers. Packets, the grouped check and the live index now agree. A file that ends lines with a lone CR is one line.
- A report that matches no keyword in the project gets a `no_match` row and no packet, with or without `--code-first`. It used to get an ordinary packet of unrelated code.
- Fill a packet's left-over space with later ranked chunks that fit. On 24 fixed questions the target line was present in 13, 19 and 22 packets at 4,000, 8,000 and 24,000 bytes, against 12, 18 and 22.
- `questions.py check` gives `non_code_citation` and exit 1 when a quote is a test, manual, comment or docstring line. `#` counts as a comment only in hash-comment languages. A decisive line over 240 characters can be checked.
- The live index: `/refresh` waits for a running refresh and then runs its own; a failing tick no longer kills the keeper threads, and status shows `keeper_error` and `last_refresh_age_seconds`; a second re-index of one file adds no duplicate rows; refresh skips `.git`, `node_modules` and the other skipped folders instead of walking them; `lane.py close` no longer re-embeds before stopping.
- `prefetch.py` refuses `{owner}`-style placeholders before `gh` runs, and its default overall deadline is 110 seconds so it ends inside a 120 second tool limit.
- `lane.py open` that gives up on the holder, or is interrupted, now stops the holder itself and not only its `keep` parent. `why_not_held` says it was stopped only when every process is confirmed gone, and names any that is not.
- A kill while the index is being saved no longer leaves a file marked done without its vectors (P2-7): `manifest.json` is written before `files.jsonl`. Loading an index already damaged this way drops those records so the files are indexed again, and a leftover shard file no longer blocks a reserved holder from saving.
- After a failed manifest write, the save step writes the manifest again before the next batch of file records. A batch of 200 could reach `files.jsonl` before its shard was listed, and those files were then indexed again.
- Meaning packets show each source line once without `--code-first` too. Overlapping chunks used to repeat their 10 shared lines, and the freed space now goes to later ranked chunks, from the local ranking and from `--live-index` alike.
- When a GitHub rate limit is spent, `prefetch.py` asks `gh` for the reset time and shares the answer across workers. After three lookups that fail or show nothing spent, it stops asking. It waits only if the reset fits inside `--deadline`. Otherwise it stops at once, names the reset time in UTC and marks rows still queued `Not requested.` It used to sleep 2, 4 and 8 seconds on every read. A secondary limit waits 60 seconds once if that fits. A spent search limit does not stop ordinary reads.
- `meaning_packet.py` no longer embeds the project for a report that cannot get a packet (empty, protected output or too long). New opt-in `--vector-cache DIR` keeps vectors between one-off runs and embeds only new, changed or moved chunks. An empty `DIR`, or one inside the project, is refused with exit 2. In a measured second run it embedded 2 texts in place of 372 and wrote identical packets.
- A small reindex no longer copies the whole vector matrix while holding the lock: the array keeps spare rows and grows outside the lock. Sixteen small trailing shards are merged into one, so repeated small reindexes stop piling up shard files. The new shards and the manifest are flushed to the disk before the old files are removed.
- `prefetch.py --paginate` without `--jq` returns object pages, such as `actions/runs`, as a list of pages even when there is only one. One page used to come back as a bare object.
- The GitHub guide runs a batch directly. The separate login check and two trial reads before it are gone.
- The full guide's GitHub example reads pull request states, and points to local Git for commit metadata already in a clone.
- A review of every function, one builder and one reviewer for each finding, fixed 86 faults. Each code fix has a test that failed before it.

  <details><summary>The 86 fixes</summary>

  - count.py` skips Windows junctions on Python 3.10 and 3.11 too. It used to walk into them and report their files as extra copies.
  - count.py build` keeps the hashes it makes while tuning, so no file is read twice. A build of 2,362 small files took about 1.0 s in place of 1.6 s.
  - count.py build --threads auto` times each reader count on the same mix of files. Small files at the start of a tree no longer make it pick one reader.
  - count.py build` checks `--seconds` and the STOP file before each file, tuning included, and prints the meter inside a batch. Files already being read are finished and saved.
  - A second `count.py build` on an index in use is refused with exit 2. Two overlapping builds could lose hash records. The lock ends with the process, so a killed build leaves nothing to clean up.
  - count.py report` no longer rescans a whole copy group for each member. 5,000 copies in one folder took 0.14 s in place of 7.1 s.
  - folder_packet.py` counts folders it cannot list and files it cannot measure in `unreadable_skipped` and names the first three. It used to say it had shown everything.
  - folder_packet.py` shows file names that UTF-8 cannot write as escapes. One such name used to fail the whole folder.
  - folder_packet.py` leaves its own packets in `--out-dir` out of the scan, so a rerun gives the same packet when `--out-dir` is inside the folder.
  - folder_packet.py` gives every folder in a run its own file: a name still taken, ignoring case, gains `-2`, `-3` and so on. One packet used to replace another while both rows said `ok`.
  - folder_packet.py`, `meaning_packet.py` and `index.py build` scan a folder with one system call per file in place of two.
  - prefetch.py` refuses the older `:owner`, `:repo` and `:branch` placeholders, which `gh` also fills from the current folder. Write a literal colon there as `%3A`.
  - prefetch.py --jq` keeps text that starts like an HTML page, such as an issue body or an HTML file. It used to fail the row.
  - When a rate-limit wait would reach `--deadline`, the `prefetch.py` row fails at once with `gh`'s own error and exit code. It used to sleep until the deadline and report exit 124.
  - A slow rate-limit lookup in `prefetch.py` no longer holds up rows that count against other limits.
  - prefetch.py --deadline inf`, or any very large value, now means about 23 days. It used to end in a traceback with no rows.
  - A `prefetch.py` list-file filter containing a NUL character fails only its own row. It used to lose the whole batch.
  - Ctrl-C stops `prefetch.py` within about a second, with exit 130 and no further requests. It used to wait for sleeping workers, which then called `gh` again.
  - find` reports and counts every matching line, not only the first in each chunk.
  - A refresh no longer drops files from the index because their folder could not be listed. If the project folder cannot be reached, the refresh fails and the index is kept.
  - lines` no longer calls a changed file re-read when it could not be read, and `lines` and `confirm` say when an indexed file is no longer on disk.
  - On Windows, a path typed in another letter case no longer creates a second record of the file.
  - Indexed files in folders such as `Venv`, which differ only in case from a skipped folder, can be confirmed.
  - The holder answers internal failures with a JSON error (500) and refuses a negative Content-Length (400).
  - holder.py` with a port in use exits 2 before it loads the index, and `keep` no longer restarts it for ever.
  - Stopping the holder no longer cuts a running write, still counts as a stop when the last write fails, and leaves another holder's `LIVE.json` alone.
  - LIVE.json` is created readable by its owner only (POSIX), and cannot reappear after a force-shut.
  - copies` says when the count index has no current hash of the file.
  - The size limit of a batch answer counts bytes, not characters.
  - Faster holder: large refreshes collect new chunks in linear time, large projects keep their chunk list between questions, and word counts survive an edit.
  - lane.py close` reports an unwritable page or a damaged `LIVE.json` as JSON with exit 7, and refuses a foreign holder before it walks the root or writes the page.
  - lane.py close` checks on Windows that the holder process has gone even when `LIVE.json` is already absent, and is not misled by a reused process id.
  - lane.py close` says at once when the holder is dead and only its notice is left (still exit 7), instead of waiting 60 seconds, and returns about 0.3 s sooner after a normal stop.
  - The closing page shows at most 200 verdicts and 300 characters of each; the JSON output keeps them all.
  - lane.py open` stops the holder it started when `LANE.json` cannot be written, and retries for about a second while another chat reads that file.
  - A second `lane.py open` of a lane that is still being opened is refused with exit 3.
  - A damaged `LANE.json` gives a JSON error with exit 4 instead of a traceback; one saved with a BOM is read.
  - A damaged `LIVE.json` no longer crashes `check`, `changed` or `status`.
  - lane.py check` and `compare` no longer drop rows for files whose name starts with `#`.
  - The disk check refuses a secret reached through a link or a trailing dot or space in the name.
  - lane.py check` never overwrites another check's default output file, and keeps its results in the JSON when `--out` cannot be written (exit 7).
  - lane.py check` is about 3 to 4 times faster through the holder and about 5 to 10 times faster from disk for 500 findings.
  - Stopping a failed `open` on Windows no longer risks ending an unrelated process that took over a dead child's id.
  - A model that fails while it runs, for example when the card runs out of memory, is left out with a `note`. The other model or keywords still build the packets.
  - A report that leaves no room for code is refused quickly instead of trying every chunk in the project (17 s to 0.07 s on 20,000 chunks).
  - With a model, chunks that share no word with the report no longer gain rank from their place in the file order.
  - Keyword ranking reads words in any alphabet, not only A to Z, and splits words about 1.7 times faster.
  - Without `--code-first`, a report whose words match only after an ending is removed is now a `no_match` row, not a packet in file order.
  - On the processor, a question is embedded alone, without empty rows (1.03 s to 0.011 s with bge-small, same vectors).
  - Packets are written whole or not at all, and a failed row leaves no new main packet.
  - This run's reports and earlier meaning packets inside the project are no longer searched as code in a one-off run.
  - An interrupted run leaves no partial vector cache file.
  - A damaged device choice file is ignored, and a timing in which no device worked is not kept.
  - An unknown `--device` and a `--batch` value such as `²` are refused with exit 2.
  - Secret screening also covers `id_dsa*`, `id_ecdsa*`, `id_ed25519*`, `deploy_key`, `*.ppk`, `*.p8`, `.htpasswd`, `.git-credentials`, `.pgpass`, `.dockercfg`, `*.tfvars`, `*.tfvars.json` and `.kube` folders, in every script that uses these rules.
  - Code packets name the first 10 test files dropped for size and count the rest, so notes on tests no longer push out the code a brief names. The row's `dropped` field still names them all.
  - Trimming a packet with many matching tests takes a few renders, not one for each dropped test: 0.02 s in place of 3.6 s for 1,000 tests.
  - A batch of briefs checks each test file's location once while the file is unchanged, and rules out files with no mention quickly. Six briefs over 300 test files took 0.27 s in place of 1.03 s.
  - A prose label such as `Step:2` no longer makes a batch list the whole root again.
  - A long run of `#`, `{}` or similar in a brief no longer hangs `packet.py`.
  - packet.py` refuses to write a packet over the brief it was built from.
  - An interrupted or failed packet write normally leaves the earlier packet whole.
  - A link that leads back to itself is reported as not found and no longer stops the batch.
  - A raw U+2028, U+2029 or U+0085 inside a JSON string no longer breaks a list-file line.
  - Quote checks no longer accept `1,000` inside `1,000,000`, `000` inside `1,000`, `3.` inside `3.5` or `.5` inside `1.5`.
  - bridge.py` starts in about half the time (151 ms to 75 ms per call) and never sends its request or token through a proxy.
  - bridge.py` exits 3 with `"live": false` when `LIVE.json` or the holder's answer is broken. It used to print its usage text or a traceback.
  - bridge.py` refuses extra arguments with exit 2, so a quote the shell split up is never confirmed in part. A flag name such as `--limit` can now be the text to find or confirm.
  - On the CPU, the live index embeds only the real rows of a batch. One short question took 20 ms instead of 429 ms, with identical vectors.
  - embed.card_memory()` reports the first card on a computer with several NVIDIA cards.
  - questions.py check` gives `non_code_citation` for lines inside a Python docstring or a `/* */` comment, for `#[` and `#!` comments in hash-comment languages, and for line comments in SQL, Lua, Haskell, Clojure and Erlang.
  - questions.py check` accepts a receipt that holds U+2028, U+2029 or U+0085.
  - job_packet.py` works when the project or output is below a folder such as `.cache` or `node_modules`, or below a link such as `/tmp` on macOS. Folders for secrets are still refused.
  - job_packet.py` refuses a file or folder swapped for a link after the check, an output inside the project under another spelling, and on Windows a path whose letter case differs from the disk. A failed run removes the folders it made.
  - With `--reserve`, the `reserved` notes name each index file that could not be reserved, with the Windows error.
  - reservation.blocked()` no longer creates the file it tests.
  - `index.py status` and `index.py --help` no longer load the embedding, saving, counting and chunking modules they do not use.
  - Building an index that is already up to date no longer loads the embedding model, and the scan line then shows the card as "not loaded".
  - A stopped index build now exits without reading the files still queued in the current batch.
  - Index builds now save and stop with an error instead of hanging when the file reader fails (including with --readers 0), and --meter 0 turns off the periodic meter lines instead of flooding the output.
  - index.py build now obeys --seconds and STOP while waiting for files, clears a leftover STOP file at the start, indexes the remaining files when one cannot be cut and names that file, and rejects --readers below 1 before loading the model.
  - Opening an index now reads its file journal line by line instead of holding the whole journal in memory twice.
  - Restarting after a kill that cut off the last line of files.jsonl no longer loses the first record written afterwards.
  - A chunk whose text contains a lone surrogate is now saved with the rest of the index instead of stopping every later save in the run.
  - Shard files and the manifest are now flushed to disk before every rename, so a power cut during indexing no longer leaves an index folder that cannot be opened.
  - Finished file records now stay queued when a journal write fails, so the next save or the dump at exit can write them instead of losing them.

  </details>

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

## Earlier public releases

The following entries are historical. Follow the current skill for commands and spending approval.

## 1.7.0 (5 December 2026)

- **Meaning packets merge two models by default** when both are installed (`bge-small-en-v1.5` and `jina-embeddings-v2-base-code`), fall back to one, then to keywords alone with a note. `--probe` prints which it will use.
- **More places to keep models:** `~/.cache/prefetch` first, then each folder named in the `PREFETCH_MODEL_PLACES` variable. `PREFETCH_MODEL_DIR` still wins when set.
- **Faster on the graphics card:** chunks are padded by length bucket (64, 128, 256, 512) in place of always 512, and the index picks its token budget from the chunk size (4,096 up to 256 tokens, 8,192 above).
- The page's pack sizes are in tokens: about 1.0 MB of notes or 2.0 MB of numbered code for a 1,000,000-token model.
- 183 offline tests.

## 1.6.0 (5 December 2026)

- **New: lane.py** holds a folder open for a big run: open, changed, check, compare, close.
- The scripts say when a reading is big enough for a planned bare-agents run (over 60,000 bytes; over 300,000, several agents).
- **Fixed: the bridge failed on a character Windows cannot print.** It printed CONFIRMED, then its usage text, and exited 2.
- Dollar amounts are written in words.
- A new test runs each test file directly and checks it runs every test in it.

## 1.5.0 (4 December 2026)

- **Fixed: the live holder read any path it was asked for**, including a file outside the folder or one with a secret name. It now reads only what a refresh would index.
- **The graphics card is released when idle** (`--gpu-idle`, default 30 s; a reload costs about 0.35 s on a quiet PC, 1.7 s on a busy one) and **a stalled card is force-shut** (`--card-timeout`): the holder exits 3 and `holder.py keep` starts it again from the SSD copy in about a second.
- The index rebuild redoes a file when its modified time changes, not only its size. One chunker, one packet check, one list-file reader; the unused `index.py query` and two flags are gone.
- 114 offline tests.

## 1.4.3 (4 December 2026)

- The skill's description now names what it does: packets for headless agents, the count that finds every copy in a big tree, the live index for checking one finding, and parallel GitHub reads. No script changed.

## 1.4.1 (4 December 2026)

- The plugin now shows as "Datasets Frontier Prefetch".
- No script or skill text changed.

## 1.4.0 (4 December 2026)

- **Tokenless count.** `scripts/count.py` walks a tree, opens nothing, then hashes only the files that could be copies. Its report says, for each folder, how much has an identical copy elsewhere and how much exists nowhere else. No model and no tokens.
- **A live directory.** `scripts/index.py` builds a warm index on the SSD that can be stopped and started and never embeds the same content twice. `scripts/holder.py` keeps it in RAM, folds changed files in, and writes a `LIVE.json` notice. `scripts/bridge.py` asks it: exact lines, a search, or `confirm <path> <line> "<words>"` to check one finding against the real lines.
- `--reserve` on the holder (Windows): the index pieces cannot be overwritten by another process, the memory is kept in RAM, and the computer does not sleep.
- **Correction:** 1.3.0 said a bigger batch embeds faster on a graphics card. A closer measurement on the same card found the smallest batch fastest. `references/meaning-packets.md` now says to start at `low`.
- Packs are sized in tokens: code runs at about 2.4 bytes a token and run notes at about 1.7.
- 101 offline tests. The index, holder and bridge were proven in use, not by tests in this suite.

## 1.3.0 (4 December 2026)

- **Meaning packets.** `scripts/meaning_packet.py` finds the code a plain-language report is about, when the report names no file. It always ranks by keywords, with the standard library alone. With an embedding model and a runtime installed it also ranks by meaning on your graphics card and merges the two. Give `--model-dir` twice to merge two models.
- `--probe` says what the machine has, times every device and names the fastest. A laptop often lists its built-in graphics chip before its real card, so the choice is made by timing. `--batch` takes low, middle or upper: how much runs at once is set by your machine.
- `--wide-bytes` writes a larger packet per report in the same run, for a second pass when a reader answers "not in packet".
- One measured example: on 54 real bugs with every file name stripped from the reports, the faulty line was in a 24,000-byte packet 33 times with keywords and 47 times with two models merged in.
- SKILL.md now lists the good options only, one per kind of job.
- 96 offline tests. The meaning path is tested with a stand-in model, so no graphics card is needed.

## 1.2.0 (4 December 2026)

- **Context packets.** `scripts/packet.py` reads a brief that names files as `path` or `path:line` and writes a small `PREFETCH.md`: the commands to run, the numbered lines around each named line, and the test lines that mention each named file.
- **Folder packets.** `scripts/folder_packet.py` packs a whole folder into one file for an agent that has no tools: its size, a tree with counts, and each text file (whole when short, its start when long). Notes and results come first, so the size limit cuts bulk.
- Both packet scripts read only inside the folder they are given, never follow a link out of it, and never open a file whose name looks like a secret.
- SKILL.md is rewritten around one table: what each fetch is for, the best-value setup, and what to warn about. The GitHub and local-git recipes moved, unchanged, to `references/`.
- The launching chat runs prefetch. The agents it feeds need neither this skill nor any tool.
- 82 offline tests.

## 1.0.2 (30 November 2026)

- The skill and script are unchanged.
- This marketplace's entry for bare-agents now says what bare-agents 1.1.0 does: Claude can pick it on its own, and it always asks before any agent runs.
- A test file drops two unused imports and an unused variable. The tests and what they check are the same.

## 1.0.1 (28 November 2026)

- This marketplace also lists bare-agents, so the pair installs from one place.
- Author and copyright holder: Datasets Frontier.
- A test module was renamed to match the plugin. The skill and script are unchanged.

## 1.0.0 (28 November 2026)

- First public release: parallel read-only `gh api` reads with rate-limit retries, paging, a size cap, a deadline, streamed rows and per-endpoint filters, plus a local-git recipe for commit subjects.
