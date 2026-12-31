# A live directory

Use a live directory when many questions or agents need the same tree. A holder keeps the text index in RAM and answers from it.

- Run commands from the skill folder. In a clone it is `skills/datasets-frontier-prefetch`. On Linux, or if `python` is not found, use `python3`.
- `project` is the folder you want to search. This page also calls it the tree or the root.
- `LANE` is the folder for one run. It holds the opening count, the index and the logs.
- `COUNT` is the folder for a separate count. `INDEX` is the folder for a separately built index.
- `MODEL` is the folder that holds your local model.
- Replace those five names with your own full paths. Do the same for `reports`, `packets`, `findings.tsv`, `checked-a.tsv`, `checked-b.tsv` and `answer.md`. Quote paths that contain spaces.
- Keep `LANE`, `COUNT`, `INDEX`, `reports`, `packets`, the `.tsv` files and `answer.md` outside the skill folder.
- Replace `src/app.py`, the line numbers, the quoted words and the questions with your own.
- Keep `LANE` and `COUNT` outside `project`. A lane inside `project` gets a count but no held index.
- See [meaning-packets.md](meaning-packets.md) for the optional packages and local model.
- This feature never launches a reader. Sending a packet to a model is a separate decision and cost.

## Costs and authority

No step here spends model tokens. Local work still uses disk, RAM and processor time.

| Step | Authority | It worked when |
|---|---|---|
| Count | Read access to the tree | The report distinguishes verified copies from unchecked files |
| `open` | None for RAM, disk and GPU use on this computer. Say that you opened it, and close it after | `status` shows `held` and `live` as true |
| `--reserve` | Authority to reserve memory and prevent sleep | The `reserved` notes show what took effect, and name each index file that could not be reserved. Print them with the command under [GPU and reservation](#gpu-and-reservation) |
| Packets | Write access to the output folder | `packets` holds output for your report |
| `status`, `compare` | Read access | You get one JSON object |
| `changed`, `check` | Lane access, as `changed` refreshes the index | You get counts or verdicts |
| `close` | Lane owner only | `state` is `closed` and, for a held lane, `holder_stopped` is true (`null` only after `--holder-ended`) |

## Count first

```bash
python -I -B scripts/count.py build project COUNT
python -I -B scripts/count.py report COUNT --depth 1
```

- The count needs no model. It hashes only eligible files that share a size with another file.
- It counts secret-looking names but never opens those files.
- `--threads auto` times 1, 4, 8 and 16 readers on the first files and keeps the fastest. With fewer than 2,000 files to hash it uses 8. On one laptop 16 readers hashed 1,856 files a second against 653 with one. Pass a number to set it yourself.
- `--meter N` sets the seconds between progress lines. In the report, `--top N` sets how many folders are listed (default 40).
- `--seconds N`, or a file named `STOP` in `COUNT`, stops the hashing. Files already being read are finished and saved, so the next build carries on. That build removes the `STOP` file itself.
- One build at a time may use `COUNT`. A second one exits 2.
- "No known copy" does not prove a file is unique. Check the files themselves before deleting anything.
- "Has a copy outside" can mean the copy is in another folder that is also going. Before a delete, check each copy against the folders that are staying.
- A file count does not prove that a repository's git history is held elsewhere. Before a delete, look up each of its ref tips in a copy that is staying.
- Run the count first on any large tree. It is free, it says how much is worth reading at all, and it is the check a delete needs.
- Hand agents the count index instead of a walk. Walk only with a pruned, time-limited `os.walk`, because raw walks of deep folders time out readers and can hang a search for over an hour.

## Hot path

Start with a small subfolder as `project`, one report in `reports` and one finding. Broaden only after these three checks pass:

1. `status` shows `held` and `live` as true.
2. `packets` holds a packet for your report.
3. The verdict from `confirm` is `CONFIRMED` for a line from that packet.

Open the lane and check it.

```bash
python -I -B scripts/lane.py open project LANE --note "parser check"
python -I -B scripts/lane.py status LANE
```

- Do not rely on the exit code. `open` can exit 0 with `held` false. When the holder is not live within 300 seconds, `open` stops it with every process it started.
- **Count-only.** `held` is false. The lane has the opening count, so `changed`, `close` and a disk `check` still work. Live packets and `bridge.py` calls need a holder. Read `why_not_held`.
- **Held.** `held` is true. It records that the holder started at opening.
- **Live.** `live` is true. The holder answers now.
- Continue only when `held` and `live` are both true.

Build the packets.

```bash
python -I -B scripts/meaning_packet.py --live-index LANE/index --root project --reports-dir reports --out-dir packets --code-first --max-bytes 8000 --wide-bytes 24000
```

- A live batch refreshes once. Finish your edits first, and run the batch again after later edits.
- A build or refresh that finds no text file at all is refused and keeps the index, because a drive that is not plugged in looks like an empty folder. If the files are really gone, delete the index folder.
- A refresh that meets a running one waits for it (up to 240 seconds), then runs its own, so it includes every edit made before the call.
- Open one packet and confirm a line from it before you add more reports.

```bash
python -I -B scripts/bridge.py LANE/index confirm "src/app.py" 12 "def main"
```

- Use a path relative to the root, with forward slashes.
- Read the printed verdict. The bridge exits 0 for both `CONFIRMED` and `NOT CONFIRMED`.
- A match can sit within three lines. Look for `on that exact line` when the line number matters.
- `CONFIRMED` proves the words are in the text the holder read. It does not prove the finding is right.
- `confirm` reads the file on disk each time. The note `unchanged since it was indexed` means the size, timestamp and chunk fingerprints also match.
- A script confirms faster than an agent. Have agents hand back the path, the line and the quoted words for each finding, and let a script run `confirm` on each before a dearer model sees them. For `lane.py check`, write them one a line with a tab between the 3 parts. 57 picks were checked in 0.6 seconds this way.

## Other live calls

```sh
python -I -B scripts/bridge.py LANE/index status
python -I -B scripts/bridge.py LANE/index refresh
python -I -B scripts/bridge.py LANE/index lines src/app.py 10 16
python -I -B scripts/bridge.py LANE/index find "parse_args"
python -I -B scripts/bridge.py LANE/index copies src/app.py
python -I -B scripts/bridge.py LANE/index ask "Which function reads the input?" --out answer.md
```

When no match fits whole under `--max-bytes` (default 24,000), `ask` shows the part of one around the line that fits the question best. If the packet says a larger limit is needed, not one line fitted: ask again with a larger limit. It does not mean nothing was found.

`find` shows the first 20 matches. Add `--limit N` for more.

Set `PREFETCH_LIVE` to the index folder to leave it out of each `bridge.py` command. Use `--model MODEL` on open to select the local model explicitly. The default refresh interval is 60 seconds. Set `--every 0` for manual refreshes. Search results can lag pending edits. Confirm important lines again.

A lane manages `holder.py keep` for you. For a separately built index use `python -I -B scripts/holder.py keep project INDEX --model MODEL` in a dedicated terminal. A standalone holder refreshes every 300 seconds by default, so pass `--every 60` to match a lane. Add `--count COUNT` so `copies` can answer. `keep` starts the holder again if it dies. Use `python -I -B scripts/bridge.py INDEX stop` to finish your standalone holder. Keep each index with one project and one writer.

After you upgrade the skill, restart any holder that is still running. For a lane, the owner closes it and opens a new one in a fresh directory. `close` does not stop the holder of a held lane that 1.13.2 or earlier opened: it exits 3 and gives the steps, which are also under [When something fails](#when-something-fails). For a standalone holder, run `python -I -B scripts/bridge.py INDEX stop` and then `holder.py keep` again.

## GPU and reservation

- Keep one lane per tree and share its `LANE/index` path, unless another chat's holder is out of date: then open your own and leave that one running. Each extra lane holds its own copy of the index in RAM. Coordinate with the owner before reusing a lane. Give `LANE/index` only to readers with the same access to the source. Only the owner should close the holder unless the user explicitly assigns that job.
- The holder loads the model at start, then frees the GPU after 30 idle seconds. The index stays in RAM.
- The next packet, `ask` or new chunk reloads the model on demand.
- In `status`, `holder.card` names the device and `holder.card_held` shows whether the model is loaded.
- `holder.last_refresh_age_seconds` is the time since the last successful refresh. `holder.keeper_error` and `holder.card_keeper_error` show the last error each background thread survived, with its time. A large age with an error means automatic refreshes are failing; read the file `holder.log` in the lane.
- `--gpu-idle 120` waits longer before release. `--gpu-idle 0` keeps the model loaded, so ask first on a shared computer.
- A reload costs about 0.35 seconds on a quiet PC and about 1.7 while agents and tests run. Holding the model costs about 260 MB of card memory. Raise `--gpu-idle` when questions come more than a minute apart on a busy PC.
- A standalone holder also takes `--card-timeout SECONDS` (default 60). An embedding that runs that long past 0.05 seconds a text means the card has stalled. The holder then ends with exit 3, which frees the card, and `keep` starts it again from the copy on disk.
- `--ram-mb N` (default 3,000) only prints a warning, once at the start, when a standalone holder uses more. It stops nothing.
- `--reserve` asks Windows to lock the index pieces, pin memory and keep the computer awake. It does not lock the project. On Linux and macOS it reserves nothing, and the `reserved` notes say so.

```bash
python -I -B scripts/lane.py open project LANE --reserve --gpu-idle 120 --note "approved long run"
```

The `reserved` notes are only in `LANE/index/LIVE.json`, beside the access token, and `status` leaves them out. Print that one key and nothing else from the file:

```bash
python -I -B -c "import json, sys; print(json.load(open(sys.argv[1], encoding='utf-8'))['reserved'])" LANE/index/LIVE.json
```

## A lane for a big run

The chat that conducts the run owns the lane. Agents inside the run do not open or close it.

For a large tree, you can build the index in stages before `open`. Repeat this command until it prints `finished`. If it exits 3, a folder could not be listed or a file could not be measured: make the paths it names readable before you repeat it. Nothing is removed from the index.

```bash
python -I -B scripts/index.py build project LANE/index --model MODEL --seconds 60
```

- Pass the same `--model MODEL` to `open`.
- Stop a build with `--seconds N`, a file named `STOP` in the index folder, or Ctrl-C. The next `build` carries on.
- `--max-tokens` defaults to 256. Shorter is faster and finds less. On one card with one small model, 128 tokens gave 385 chunks a second and placed 30 of 54 bugs, 256 gave 174 and 35, and 512 gave 56 and 41 (meaning ranking alone, 4,096 tokens a call). Use 256 to map a big tree, and 512 where finding the exact code matters.

### Tune the index

`tune` times three token limits and four budgets on a spread of your project's own text, on this machine. It writes nothing to the project or an index. With the default `--device auto`, a first run saves the device choice beside the model. It takes about five minutes on an 8 GB laptop card. Do it once for each machine.

```bash
python -I -B scripts/index.py tune project --model MODEL
```

- Read `worth_setting` on the last line. When it is empty, leave `--token-budget` out: the default is within a tenth of the best.
- When it names your token limit, pass the number beside that limit in `fastest` to `build` as `--token-budget`.
- On the processor it tries smaller budgets, down to one text a call. It is much slower there, so add `--chunks 64`.
- Close other programs that use the graphics card first. It counts the better of two passes for each setting, but a program that stays busy still skews it.

The default is 4,096 tokens a call up to 256 tokens a chunk, and 8,192 above. On an 8 GB laptop card with one small model, the largest budget was the slowest at every length:

| Longest chunk | Fastest budget | Chunks a second |
|---|---:|---:|
| 128 tokens | 4,096 | 385 |
| 256 tokens | 4,096 | 174 |
| 512 tokens | 8,192 | 60 |

- `--readers N` sets the files read at once (default 16) and `--meter N` the seconds between progress lines (default 10).
- Each progress line ends with what limits the run: `SSD`, `CPU` or `GPU`. In the build measured below it was the card. The drive was 97% idle.
- Text that appears twice, anywhere in the tree, is embedded once.
- Progress is saved in pieces of 4,096 chunks, each written whole. A crash loses at most the piece in progress.

### Work in two grabs

1. **First grab.** Open the lane, then run the work.
2. **Second grab.** Run `changed` and `check` to see where the work went and confirm it, then `close`.

You never read the whole lane. Go to the files you wanted changed, or let `changed` show you where to look.

After the run, list the changes and check the findings.

- Save findings as UTF-8, one per line, with tabs between path, line and quoted words. A line starting with `#` is a comment, unless it is a full row for a file whose name starts with `#`.

```text
src/app.py	12	def main
```

```bash
python -I -B scripts/lane.py changed LANE
python -I -B scripts/lane.py check LANE findings.tsv --out checked-a.tsv
```

`changed` first asks the lane's own holder to re-read the edited files. A holder of another root or another open is asked nothing, and `holder_refresh` is then `null`, as it is when the holder is silent or refuses. On a lane an earlier version opened, which names no open, the holder is judged by its root alone. Add `--no-refresh` when you only want the lists.

A second chat on this computer, on any login, can check the same findings. Tell it: "Enter this lane, run check on these findings, and we compare." Then either chat can compare.

```bash
python -I -B scripts/lane.py check LANE findings.tsv --out checked-b.tsv
python -I -B scripts/lane.py compare checked-a.tsv checked-b.tsv
```

- `check` exits 5 when any finding is not confirmed.
- Each `check` row records the route, `holder` or `disk`. Both read the file for confirmation. Only the lane's own holder is asked, judged as `status` judges it; with any other notice every row is `disk`. Check the exact-line flag separately.
- `compare` exits 0 for agreement and 6 for a difference.
- `compare` matches rows by path and line. All quotations at a location count, including repeated ones. Different wording, verdicts or exact-line flags produce a difference. The order of rows and the checker used do not matter.

Only the chat that owns the lane runs `close`, on the computer and login that opened it. `close` checks the computer and the login: a lane opened elsewhere is refused with exit 3, and nothing is stopped or written. It also stops only the holder that its own `open` started. It knows that holder by a word the open gave it, which the holder publishes in `LIVE.json` and keeps over a restart. It cannot check which chat on this login owns the lane: that is still yours to keep.

```bash
python -I -B scripts/lane.py close LANE
```

- `close` writes `LANE/CLOSE.md` and stops the holder. `--page FILE` puts the page somewhere else. It must be outside the project, and either a new name or the page of an earlier close of this project. Any other file is refused before the holder is asked to stop, and the lane stays open. A lane that is itself inside the project keeps its pages in its own folder. The page holds your note, the times, the counts and the lists of files, cut at 200 each. It also holds the first line of every `VERIFY-REPORT.md` that was added or changed inside the project, so end each checker's work with one and put the verdict on its first line. It does not delete or move project files.

## Measured once

These numbers are from one tree of 320,000 files and 12 GB on one laptop, measured once.

| Step | Result |
|---|---|
| Count | Counted in 23 s. 308,000 files hashed in 158 s. 61% of the space was copies |
| Index | 162,591 text files in 32 minutes. 238,280 unique chunks (26% of all). 705 MB on disk |
| Hold | Loaded in 8 s. 816 MB of RAM. Back in 10 s after a hard kill |
| Bridge | Lines of a file in 0.13 s. A search by meaning over 238,280 chunks in under 1 s |

- A whole drive of 2.4 M files was counted and hashed in 41 minutes.
- Holder RAM came to about 5 MB for every 1,000 text files, because copies are held once. 150,000 files came to about 520 MB.

## When something fails

- **`held` is false and `live` is not true.** Read `why_not_held`. If it says the holder is not confirmed stopped, check whether the processes it names are still running. If one is, stop here and ask the owner. Otherwise read `index.log` or `holder.log` in the lane. Close the lane, fix the cause and open a new lane in a fresh directory.
- **`held` is true but `live` is false.** Read `notice` first. If it names a holder of another root or another open, that holder is not this lane's and `status` asked it nothing: do not use it, and tell the owner. Otherwise pause the batch. The holder may be restarting, so check `status` again every 30 seconds. If `live` is still false after 300 seconds, stop, read `holder.log` in the lane and tell the owner.
- **`held` is false but `live` is true.** `close` will not stop this holder. Do not stop it because the two disagree. Tell the owner, who first establishes whose holder it is from `notice`, `root` and `why_not_held`.
- **The project folder cannot be reached.** Make the folder reachable again. If you opened with `--every 0`, run `python -I -B scripts/bridge.py LANE/index refresh`. Then check `holder.last_refresh_age_seconds` in `status`: it is the time since the last successful refresh. Until a refresh succeeds, the index is kept as it was, and `find` and `ask` answer from it. Files in a folder that cannot be listed stay indexed until they are known to be missing.
- **`cannot start: port ...`.** Another program listens on the port given to `holder.py --port`. `holder.py` exits 2 before it loads the index and `keep` does not try again. Leave `--port` out to get a free one.
- **Exit 3 from `lane.py`.** The lane is in the wrong state, another open or close of it is still running, a holder notice exists, or (from `close`) the lane was closed and opened again after this close began. Do not delete `LIVE.json` or `open.lock` to get past it. From `close` it also means the close was refused and nothing was stopped: see the entries for exit 3 from `close` below.
- **Exit 4 from `lane.py`.** The folder has no `LANE.json`, or the file is damaged.
- **Exit 7 from `open`.** The count failed, or `LANE.json` could not be written. Read `error`, then `count.log`.
- **Exit 7 from `open` or `close`, "The lane could not be locked".** The system would not lock `open.lock` in the lane's folder, as on a drive without file locks, so two opens or closes of it could not be kept apart. No lane was opened or closed. Check this folder or use a local drive. `open` may already have made the lane folder and `open.lock`; nothing else. A lock failure can pass, as when a share drops for a moment: retry on the same computer and login once the folder is reachable again. Put new lanes on a local drive. Do not move or delete a lane's records while a job could still be using it, and do not delete `open.lock`.
- **Exit 7 from `check`.** The output file could not be written. The results are still in the printed JSON.
- **Exit 7 from `close`.** Read `state` in the output first, then `error`. Exit 7 alone is not a reason to close again.
  - `state` is `closed`: the lane closed, but the step that compares the project failed. Do not close it again.
  - Anything else: the lane is still open. The closing page (`LANE/CLOSE.md`, or the `--page` path) could not be written, `LANE/index/LIVE.json` is damaged or the holder has not stopped.
  - "holder has not stopped yet" comes with `wait` and `waited_seconds`. `close` waits twice. `"wait": "notice"` means `LIVE.json` was still there after 60 seconds. `"wait": "keeper"` means the notice had gone, or was absent when this close began, but the holder's keeper process was still running 5 seconds later. Each time is that wait alone. Run `status` on your own lane, and close it again only once the holder has gone.
- **Exit 7 from `close`, a notice that was kept.** `close` clears the `LIVE.json` of a holder that it can confirm has ended and can show is its own: the lane was opened by this version on this computer and login, the system gave a machine id and a login id, and the notice carries that open's word. Otherwise it keeps the file and names it. Remove the file yourself only when `close` names it and you have confirmed that the holder's process has ended. Then close again.
- **Exit 3 from `close`, naming an earlier version.** A held lane opened by 1.13.2 or earlier does not say which holder is its own, so `close` does not stop it. It does not clear that holder's notice either. On the computer and login that opened the lane, stop the holder yourself with `bridge.py LANE/index stop`. Confirm that its process has ended and that `LANE/index/LIVE.json` is gone. If the holder had already ended and left that file, remove it yourself. Then run `lane.py close LANE --holder-ended`. A plain `close` is refused again at that point, because nothing shows `close` that the holder has ended.
- **Exit 3 or 7 from `close`, asking for `--holder-ended`.** No notice is left, and `close` cannot show that the holder has ended: the lane names no holder process, the process cannot be seen from here, or this computer gives no machine id or login id. The lane stays open. `--holder-ended` is your own word that the right holder has ended, so give it only after you have confirmed that yourself, on the computer and login that opened the lane. With it, `close` asks nothing of any holder and ends no process. It reports `holder_stopped` as `null`, which means the stop was not confirmed by `close`. While a `LIVE.json` is still there, the flag is refused with exit 3.
- **Exit 7 from `close`, a notice appeared.** A holder wrote `LIVE.json` while the lane was being closed. The lane stays open and the notice is left whole. Find out whose holder it is before you close again.
- **Exit 3 from `close`, "foreign holder".** The notice in `LANE/index` is not from the holder this lane's `open` started: another root, or another open's word. Nothing was stopped. Find out whose holder it is before you do anything to it.
- **Exit 2, 3 or 4 from `bridge.py`.** Exit 2 means bad usage, including too many arguments: quote any text with spaces, because a quote the shell split up is refused. Exit 2 also means an `--out` file could not be written. Exit 3 means no live holder answers, or `LIVE.json` is broken or the reply is not whole JSON. Exit 3 with `"live": true, "busy": true` means the holder is still working and did not answer in time: ask again and keep to the one holder. Exit 4 means the holder refused the request or gave an answer the bridge cannot read.
- **Packages seem missing.** `-I` ignores user-site packages. Use a Python environment that contains the optional parts.

## Limits

- **Modified times.** Search, `changed`, refresh and `lines` can miss a same-size edit that keeps the original modification time. Use `confirm` or read the file directly to check a finding.
- **Age.** `find` and `ask` read the index. `--every` sets the wait between automatic refresh attempts, with 60 seconds for a lane and 300 for a standalone holder by default. Zero disables automatic refresh. A slow or failed refresh can leave older results. Check the last successful refresh and any keeper error. Use `confirm` for a current line on disk.
- **Re-indexing.** For a new snapshot, close the lane and open one in a fresh directory. Reopening the same lane can reuse the old record. Confirmation alone never rewrites search results.
- **Hashes.** Count hashes are reused when size and time match. They describe the last count, not the file now.
- **Root label.** `ROOT.sha256` hashes the resolved root path, not the contents. Moving the root requires a new index.
- **Unlabelled indexes.** Keep old ones for reporting only. Build a new index and never add the label by hand.
- **Exclusions.** The walk skips links, junctions, inaccessible entries and names with line breaks. The index also skips secret-looking names, skipped folders, data files (`.json`, `.jsonl`, `.csv`, `.tsv` and logs), other unsupported types and files over 400,000 bytes. `changed` still lists every kind of file, because the count sees them all. `confirm` answers `not an indexed text file` for those.
- **Secrets.** Detection uses names. A secret inside an ordinary source file can enter the index.
- **Storage.** The index stores source text on disk and in RAM. Closing keeps the disk copy, and old text can remain after a file changes. Check `holder.ram_mb` in `status`, as nothing caps RAM.
- **Reach.** The holder listens on this computer only.
- **Isolation.** Neither a lane nor a copied job is a sandbox.
- **The lock file.** `LIVE.json` is the holder's notice. `LANE/index/LIVE.lock` beside it is how a holder and `close` take turns at that notice. It can stay after a close, or after a start that failed, so it never shows that a holder is live. Leave it there, and never delete it to get past an error.
- **Private files.** Keep `LIVE.json` private, as it holds the access token, port and root path. Never commit it, paste it or put it in a packet. Treat the whole lane as private too, because its logs, index and closing page can reveal paths or source text.
