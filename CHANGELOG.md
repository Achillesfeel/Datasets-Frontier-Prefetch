# Changelog

## 1.11.2

- The example search now uses the graphics card by default. Earlier examples carried `--keywords-only`, which skips it. The scripts are unchanged: `--device auto` still picks the fastest device and falls back to the processor or to keywords.
- The skill page says again to run text ranking on the GPU.
- Opening a RAM index and using the GPU no longer ask for approval. Both are local. `--reserve`, which also keeps the computer awake, still does.
- Chats that search one tree are told to share one lane and close it after, which saves RAM.

## 1.11.1

- When the prefetch holder is running but does not answer in time, bridge.py now prints "live": true and "busy": true with a note to ask again, still with exit code 3, instead of saying the directory is not live.
- If `lane.py open` is killed while it waits for the holder, `status` now shows the lane as "opening" and `close` stops the holder and closes the lane, and in `check` a very long line now refuses only the findings next to it, not every finding in that file.
- If an index build fails partway, for example because the disk is full, it now prints one line saying what failed and that the finished part is saved, and exits with code 1 instead of showing a command-line usage error.
- `questions.py check` now accepts untouched packets containing a lone carriage return that were packed by an older release, and if a packet still does not match it tells you to pack it again.
- A third pass settled the fixes a reviewer had sent back and every open review remark. Each code fix has a test that failed before it.

  <details><summary>The 65 fixes a user can notice</summary>

  - `bridge.py ask` now accepts a text that reads like one of its flags after other flags, so a lone last argument is always taken as the text, and the help no longer says that find and ask always reject a text the shell split up.
  - The embedding helper now runs `cuda:N` on CUDA card N and rejects unknown device names with a clear message instead of sending them to DirectML.
  - Two holders on the same index no longer overwrite each other's LIVE.json or share a temporary file: the newest holder keeps the notice while it is running, and the help text now says that on Windows the token is protected only by the index folder's access rights.
  - A STOP file created while a build is starting up now stops that build, older ones are removed with a notice, and the meter's times and rates no longer include the scan or other preparation.
  - On Windows, a failed `lane.py open` no longer waits the full 10 seconds and names an unrelated process it cannot open when that process only lists a reused process id as its parent.
  - The disk check in `lane.py check` now applies every secret-name rule to the resolved path, does not hang on a pipe swapped in before the open, and refuses a needed line over 64Mi (67,108,864) characters instead of loading it whole.
  - `lane.py check` now reads the remaining findings from disk once the holder stops answering, and no longer uses a holder whose LIVE.json names a different root.
  - A meaning packet run without --wide-bytes now says in the row's note when a wide packet from an earlier run was left in place and may be out of date.
  - A file that cannot be read no longer stops the whole packet: a file the brief names is listed under "Not included" with the reason, and a test file is skipped.
  - An empty PREFETCH.md left by an interrupted write no longer makes later packet.py runs refuse to replace it.
  - Prefetch now applies a stated Retry-After to the whole batch, never retries before it ends, returns GitHub's error at once when the wait does not fit, and retries after a short backoff when the stated wait is 0.
  - Grouped questions now show a stray carriage return inside a packet line as a space, so it can no longer start a new line or forge a code section.
  - Docstring lines cited from Python files that do not parse are now reported as non_code_citation instead of quote_checked, unless the file leaves a triple quote open.
  - The reservation check no longer reports a file as reserved merely because it is read-only or its permissions deny writing.
  - The folder table of `count.py report` now lines up for names with separate accents or wide characters, and cutting a long name no longer drops the accent of its last letter.
  - Piping `count.py build` or `count.py report` into a command that closes early, such as `head`, no longer stops the work with a usage error: the build finishes hashing and the report still writes report.json.
  - Folder packets now show control characters, line breaks and backslashes in file and folder names as escapes, so a name can no longer forge a heading or line.
  - The holder's ask command no longer fails when a result comes from a file whose name is not valid UTF-8; the undecodable bytes are shown as escapes in that result's heading.
  - On Linux and macOS, indexed files whose names contain a colon or a backslash can now be read back and confirmed.
  - A build ended by SIGTERM or SIGHUP now saves the chunks and file records it was holding before the signal ends the process, and an ignored signal (as under nohup) stays ignored.
  - On Linux and macOS, the job folder made by job_packet.py can now be opened only by the user who created it, so copies of private source files are no longer readable by other local users.
  - `lane.py open` now prints its JSON error and exits with code 7, instead of a traceback, when the lane folder or its lock file cannot be created or written, for example because it belongs to another login.
  - `lane.py check` now says when a file cannot be read because permission is denied, or because of another disk error, instead of saying the file is not on disk.
  - On Linux and macOS, closing a held lane now waits up to five seconds for the holder process to end, and keeps the lane open with exit code 7 if it is still running.
  - With --live-index, a report inside the project is now left out of its own packet even when its path or the project's is typed in another letter case than on disk.
  - On Linux and macOS, meaning_packet.py --reports-dir now also picks up reports with an upper-case or mixed-case .md suffix, skips macOS ._ files, says when the folder cannot be listed, and on macOS refuses report names that differ only in Unicode form.
  - A path that goes through `..namedfork` is now refused when the name before it looks like a secret, such as `.env/..namedfork/data`.
  - packet.py now finds a file by name when the brief's spelling differs from the disk only in letter case or Unicode form, while an exact spelling still wins and bare prose labels are still ignored.
  - A file that cannot be read because of its permissions, or its folder's, no longer fails the whole packet: if the brief names it, it is listed under "Not included" with the reason.
  - When gh is not found, the error now says that only absolute PATH folders were searched, shows that PATH and explains how to fix it.
  - questions.py now stops with a clear message that it needs Python 3.9 or newer, instead of a traceback on older versions.
  - The prefetch guide now says to stop when every GitHub read in a batch fails and to run `gh auth status` before retrying.
  - The GitHub reads guide now says the 60-second wait for a secondary rate limit applies only when the reply states no Retry-After.
  - The GitHub reads guide now shows the owner-wide code search with an encoded colon, run through the helper instead of raw `gh api`.
  - The live directory guide now says that `holder.log` is a file in the lane, not a field in the `status` output.
  - The meaning packets guide now says the vector cache keeps one file for each combination of model, device, `--batch` and runtime version, not one per model.
  - A LIVE.json whose port is an infinite number now gives the "not usable" note and exit code 3 instead of a traceback.
  - When the holder's reply is cut short or cannot be read, the note now says no usable answer came from the holder instead of saying it does not answer; the exit code is still 3.
  - The count.py help now says that a STOP file is noticed within about half a second, while --seconds is checked before each file is opened.
  - The packet header now says that items it could not list or measure are missing from the tree, file counts and contents but are counted as unreadable in the last line.
  - A refresh now always stops with an error and keeps the index when the project folder cannot be reached, even if the walk reported no inaccessible folder.
  - A file not yet indexed is now refused when its folder is on the skip list under a name with capital letters.
  - A stopping holder now leaves LIVE.json in place when it cannot read whose notice it is, and a normal stop reports that it could not be removed.
  - The build help and the script description now say that --meter 0 turns the periodic meter off.
  - When some files cannot be indexed, build now prints the final meter line and the summary, then exits with code 1 and a message giving the number of failed files and the first error, instead of a traceback or a usage error.
  - Reading LANE.json or LIVE.json now retries for about a second when access is denied, so a healthy lane or holder is no longer reported as damaged while its note is being replaced.
  - When a failed or interrupted open has confirmed that its holder ended, it also removes a damaged LIVE.json, so the next open is not refused because of it.
  - The closing page and the output of close now show the first line of a VERIFY-REPORT.md correctly when it was saved as UTF-16 or UTF-8 with a byte order mark, as Windows PowerShell 5.1 does.
  - The vector cache now checks the content of every file beside the model, so replaced weights never reuse old vectors and a changed file time alone no longer discards the cache.
  - Existing vector caches for models with other files beside them are rebuilt once after this update.
  - The saved device choice is timed again when the list of available devices changes, so a newly installed graphics runtime is tried without --probe; existing saved choices are timed again once.
  - On Windows with Python 3.9, a relative --vector-cache folder that does not exist yet is now refused when it lies inside the project.
  - The bare word `deploy_key` in a brief is no longer reported as a secret file; it still counts with a folder or a line number.
  - File names in square brackets, such as `[app.py]`, `[src/app.py]`, `[app.py:10]` and `[[app.py]]`, are now recognised.
  - When a Markdown link's label and target have the same file name, the packet uses the target's path, with the label's line number if the target gives none.
  - In a list-file run, when a brief causes the root to be listed again, that brief and later ones on the same root also find test files added since the first listing.
  - Endpoints with percent-encoded braces (%7B and %7D) are accepted again, and the error for raw braces or placeholders now names those encoded forms.
  - When a rate-limit wait would leave less than two seconds before --deadline, the row now returns at once with the rate-limit error or hold reason instead of sleeping first.
  - A reply with JSON nested too deeply to process now gives an error row for that endpoint, and the other rows are still printed.
  - A deeply nested rate_limit reply now counts as a failed lookup instead of ending the batch.
  - An unexpected error while reading one endpoint now gives an error row for it instead of ending the batch with a traceback.
  - In Python source with Windows line endings, a string on the line after a backslash continuation is no longer mistaken for a docstring when a citation is checked.
  - A file that cannot be reserved is now noted once however often it is retried, and the note goes away once the file is reserved.
  - The request to keep the computer awake now lasts until the reservation is released, even if the thread that asked for it ends, and can be released from any thread.
  - If Windows refuses the request to keep the computer awake, the notes now say so instead of claiming the computer will not sleep.

  </details>

## 1.11.0

- **Behaviour change:** an index folder now accepts one writing process at a time; a second process that tries to write it stops with a clear error and a non-zero exit instead of overwriting shards or the manifest (a new empty writer.lock file appears in the folder).
- **Behaviour change:** `index.py build` now refuses with exit code 3, naming the paths, when a folder under ROOT cannot be listed or a file cannot be measured, instead of silently removing those files from the index.
- **Behaviour change:** `count.py report` groups by folder only. At `--depth 2` a file such as `src/a.py` had a row of its own, and two copies in one folder counted as copies outside it. The keys and numbers in `report.json` change, so an older report does not compare with a new one. Files at the top of the tree are under `.`.
- **Behaviour change:** `packet.py --list-file` exits 2 before writing anything when two briefs would write one packet, and names both. The second used to replace the first while both rows said `ok`.
- `lane.py changed --no-refresh` lists the changes without asking the holder to re-read the edited files first. With 200 edited files the refresh was 1.9 of 1.97 seconds. The default is unchanged.
- **Behaviour change:** a quote that is part of a comma number is never confirmed. `12` and `500` used to pass against `12,500`. A list written without spaces, such as `80,443`, looks the same, so quote it whole.
- **Behaviour change:** `count.py build` counts online-only OneDrive, Dropbox and iCloud files with their size and never opens them, because a read downloads them. It says how many were left unchecked. On Linux it does not walk `/proc` or `/sys` unless one is the root itself.
- A second review, one builder and one reviewer for each finding, fixed 169 more faults in the code, the guides, the way the two tools meet, and running on Linux and macOS. Each code fix has a test that failed before it. The Linux and macOS cases were simulated on Windows, not run there.

  <details><summary>The 140 other fixes a user can notice</summary>

  - With --paginate and --max-bytes, prefetch now stops gh as soon as its output passes the cap and reports the size in the row as a lower bound, instead of fetching every page until the deadline.
  - lane.py open now refuses, with exit code 2 and a clear message, a --model or PREFETCH_MODEL_DIR value that ends in @mean, because the holder supports cls pooling only.
  - A build that fails part-way, for example when the card runs out of memory, now still saves everything already embedded instead of losing it.
  - bridge.py ask --out now reports an unwritable output path in one line and exits 2 instead of crashing with a traceback, and writes the packet on Python versions before 3.10.
  - `bridge.py ask --out FILE` no longer exits 2 with the usage text and an empty file when the packet holds a character that cannot be encoded as UTF-8; the character is written as `?`, as it already is on stdout.
  - The index root marker ROOT.sha256 is now created atomically with its full content, so an interrupted first build no longer leaves an empty marker that blocks later builds, and a concurrent first build on the same root no longer fails with a raw 'File exists' error.
  - count.py now treats every file as secret (counted, never opened or hashed) when ROOT itself is, or lies below, a folder named in the secret-folder list.
  - count.py build --threads auto now picks the reader count with the fastest unrounded files/s, instead of falling back to 1 reader when the rounded rates tie on trees of large files.
  - A hashes.tsv line cut short by a killed or interrupted build is now ignored and no longer makes later builds and reports exit 2 or swallows the next stored hash.
  - count.py build now rewrites hashes.tsv on each run so it keeps only one current line per file still in the tree instead of growing without bound.
  - count.py build no longer prints a progress line after every 2,000-file batch when --meter is 0 or negative.
  - Embedding a chunk that tokenises to zero tokens now attends to one pad token instead of returning a zero or NaN vector.
  - folder_packet.py now recognises its out-dir inside the folder by directory identity rather than path text, so earlier packets are left out even when --out-dir or the folder is typed in a different letter case on a case-insensitive volume.
  - folder_packet.py now names a subfolder whose link status cannot be checked (Windows, Python before 3.12) at the top of the packet and counts it in unreadable_skipped instead of dropping it silently.
  - folder_packet.py now reports a failed row and carries on with the other folders when an existing output file cannot be opened, instead of stopping with a traceback.
  - folder_packet.py now writes each packet to a temporary file and renames it into place, so a failed or interrupted run no longer destroys or truncates the packet from an earlier run.
  - The holder's card watchdog now also sees a model reload that hangs after the card was released, so a stuck load is force-shut (exit 3) like a stuck embedding instead of blocking every later question.
  - A refresh no longer drops, or reports as deleted, a file that a question indexed while the refresh was still walking the tree.
  - A refresh now reports `unreadable_files` when a changed file could not be read, instead of silently counting it as folded in.
  - The holder now answers /lines and /confirm for an indexed file in a folder such as Venv when the request spells that folder in another case (venv), instead of refusing it as not indexed.
  - The holder now refuses a path containing a NUL character like any other path it may not read (a normal "not found" answer rather than a 400 "malformed" error), and a refresh no longer aborts on such a path in its records.
  - The holder now maps a path typed in a different case or Unicode form to the disk's own spelling on case-insensitive macOS volumes, so a file no longer gets a second index record.
  - The holder now caches the list of permitted chunks until a file changes even when there are at most 2000 of them but they are too large to keep in full, so repeated /chunks calls no longer walk every hash under the lock.
  - The holder now reads and drops the body of a /chunks-many batch it refuses as too large, so the client receives the 400 "the batch is too large" reply instead of a connection reset.
  - The holder now sends each reply's headers and body in a single socket write, so the body is no longer a second small send that Nagle's algorithm can hold back.
  - Stopping the holder now waits for a write to the SSD copy that is still running, however long it takes, instead of closing the index underneath it after 30 seconds.
  - A holder stopped on purpose now exits 0 even when LIVE.json cannot be removed (for example while another process has it open on Windows), so `holder.py keep` no longer starts it again.
  - `holder.py keep` now exits with code 2 (CANNOT_START) instead of 1 when its pre-start check finds a mistake every start would repeat, such as a missing model folder or a malformed manifest.
  - index.py build now names each file it could not read on stderr and counts them in its last line, instead of skipping them silently and leaving their old records in place unannounced.
  - index.py build no longer leaves its reader thread and reader pool running after a stop when the queue was full, which matters to processes that import and call build().
  - index.py build no longer hands the same batch of chunks to the saver twice when Ctrl-C arrives while a batch is being saved.
  - Fixed index.py build so a Ctrl-C arriving while a chunk is being buffered can no longer save a chunk hash without its text and vector.
  - job_packet.py no longer rejects OneDrive, deduplicated and other non-link Windows reparse points as "link or junction"; symlinks, junctions and mount points are still refused.
  - job_packet.py now rejects a --files name whose spelling differs from the directory entry on case-insensitive volumes on every platform (for example README.MD for readme.md on macOS), not only on Windows.
  - lane.py now recognises a lane inside ROOT, and a lane that is ROOT itself, when the path is typed in a different case on a case-insensitive volume such as the macOS default, so the lane's own files are no longer counted or reported as added.
  - lane.py check now reports a finding whose path holds a NUL character or names a symlink loop as NOT CONFIRMED with a note, instead of ending the whole check in a traceback.
  - lane.py check now splits the findings file on line ends only, so a quoted line containing a form feed or another Unicode separator stays one whole finding instead of being cut in two.
  - lane.py close now names LIVE.json and how to recover when the holder gave no answer to /stop and the wait ran out, as happens when a dead holder's process id has been reused.
  - lane.py close no longer fails with "left LIVE.json behind" when the holder stopped cleanly and removed LIVE.json but its /stop reply was lost; the lane is now closed.
  - lane.py close no longer exits 7 with 'holder has not stopped yet' when the holder has removed LIVE.json but Windows will not let this login look at its process; the lane closes with holder_stopped null, as a second close already did.
  - lane.py close now prints a JSON error and exits 7, instead of a traceback, when LANE.json cannot be written after the closing page is written and the holder stopped, so the caller knows to close again.
  - A file whose name or text cannot be encoded as UTF-8 no longer stops a report's packet from being built; the offending characters are shown as ? in the packet.
  - The device probe now times with a high-resolution monotonic clock over 32 sample rows and credits each device with the rows it actually computed, so the fastest device is no longer chosen by clock noise or understated for graphics cards.
  - Device auto-selection now times every DirectML adapter, so a built-in graphics chip that cannot run the model no longer hides the real card listed after it.
  - Meaning ranking now scores all chunks with one matrix product per model and report instead of one numpy dot product per chunk, which removes tens of seconds of overhead on large projects.
  - With --wide-bytes, a report whose main packet cannot be replaced now gets its previous wide packet put back, so a failed row no longer leaves a new wide packet beside the old main one.
  - When a report fails, meaning_packet.py now removes the meaning packets an earlier run left at that report's output paths, so a failed row never leaves an out-of-date packet behind.
  - With --live-index, reports that lie inside --root are no longer ranked into their own packets, matching the non-live path.
  - Files inside a folder named `secrets` or `.secrets` are now refused as secrets and never copied into a packet, the same as files under `credentials`.
  - A file name in a brief that is too long for the file system is now listed as not found instead of failing the whole packet.
  - A brief whose only file-like tokens are prose labels such as Step:2 now gets the 'the brief names no file' error instead of a 'could not be read' error with empty brackets.
  - A file or folder name that cannot be encoded as UTF-8 no longer stops the packet from being built; the name is written with `?` in place of the bad characters.
  - Building a packet from a brief that names thousands of places no longer re-renders the whole packet for each excerpt dropped for size; the packet's contents are unchanged.
  - A list-file line whose own span or max_bytes is below 1 is now refused with a message that names the line, as other list-file errors do.
  - The --list-file help now says that only --command, --span, --max-bytes and --tests fill in what a line leaves out, and that --root, --brief and --out cannot be combined with it.
  - A list file line with JSON nested too deeply to parse is now reported as the usage error "list file line N is not JSON" with exit code 2 instead of a traceback with exit code 1.
  - A row that waits for another row's rate-limit lookup now measures the time left until the reset after that wait, so it is no longer refused as too far away or left sleeping past the reset.
  - A request that waited out a rate-limit hold now checks the hold again after sleeping, so it is no longer sent while a hold extended by another worker's refusal is still running.
  - An empty --jq filter is now treated as no filter, so the row's data is parsed JSON instead of one raw string and --first-line correctly reports that it needs a filter.
  - When interrupted without --jsonl, prefetch now prints the rows that had already finished, with the unfinished ones as exit 130 error rows, before it exits with 130.
  - `questions.py pack` now names the packet it could not read instead of failing with a bare "invalid or missing input file".
  - check now names results.jsonl and the line number when a receipt line is not valid JSON, instead of showing a bare JSON parser message; the exit code is unchanged.
  - A failed reserved append now raises an OSError that carries the real Windows error code, subclass and text, and a short write is reported as its own EIO error instead of a stale or zero code.
  - Corrected the save.py module docstring to list the texts-NNNNN.json shard file and to say that the open shard's chunk texts are held in memory alongside its vectors.
  - Opening an index folder while another process closes a shard no longer marks that process's correctly saved files as deleted in files.jsonl.
  - Fixed the final shard being saved with more vectors than hashes or texts when Ctrl-C arrived while chunks were being queued; the half-added chunk is now dropped and its file is indexed again on the next run.
  - Opening an index folder now removes shard files left behind by an interrupted or blocked merge, which previously stayed on disk for good.
  - Saving the manifest now retries for about half a second when another program briefly has manifest.json open on Windows, instead of failing the save and redoing the last shard's files on the next run.
  - Fixed the file journal so that when the same file is queued twice in one run, an older record still waiting for its chunks can no longer be written after the newer one and win on reload.
  - A journal append retried after a failed write (for example a full disk) now starts on a fresh line, so the first retried record, such as a file removal, is no longer lost.
  - Closing an index now still saves the manifest and finished file records when the final part-shard write fails, and a failed close can be retried.
  - `bridge.py ask --out FILE` now writes the packet on Python 3.8 and 3.9 instead of crashing with a TypeError.
  - bridge.py no longer prints a BrokenPipeError traceback or exits 1 or 120 when the reader closes the pipe early (for example `| head`); it exits quietly with its documented code.
  - The one-build-per-index lock now works on NFS under Linux, where the marker must be opened for writing before an exclusive lock can be taken.
  - count.py build no longer opens files that macOS has evicted to iCloud (dataless), so hashing does not download them; they stay counted and are left as pending hashes.
  - count.py build now adds "unreadable: N" to its final line when files could be listed but not opened, so a pending-hash count that never reaches zero is explained.
  - folder_packet.py now fails the row (ok: false, exit 1) when the folder itself cannot be listed, instead of writing an empty packet and reporting success.
  - folder_packet.py no longer counts macOS AppleDouble `._name` metadata twins as text files or as binary skips; they still count toward the folder's file and MB totals.
  - folder_packet.py now exits with "folder_packet.py needs Python 3.10 or later" on an older Python instead of failing with an unexplained TypeError.
  - folder_packet.py no longer crashes with a TypeError on Python 3.9 (the python3 that macOS ships) when writing the packet.
  - folder_packet.py no longer stops with a traceback on Python 3.10-3.12 when a folder argument or --out-dir is a symlink loop; the looping folder now gets one failed row and the other folders are still packed.
  - The holder no longer waits about a second before reporting a permission error when replacing a file on Linux or macOS; the retry now applies only on Windows, where it is needed.
  - The holder now refuses a looping symlink with its normal answer instead of raising RuntimeError on Python 3.12 and earlier.
  - The holder's /copies answer now finds a file whose name contains a backslash on Linux and macOS, translating backslashes to slashes only when the path as given is not in the count index.
  - The holder's last_refresh_age_seconds in /status and LIVE.json now counts time the computer spent asleep, instead of stopping with the monotonic clock on macOS and Linux.
  - The holder now finishes its last write, releases its reservation and removes LIVE.json when it is ended by SIGTERM or SIGHUP on Linux and macOS, and still exits with that signal's status.
  - build no longer aborts when a file name is not valid UTF-8: the name is made safe before it is embedded, and the index still records the real name.
  - A --files entry that uses a Windows reserved device name (such as aux.c or nul) is still rejected, but the error message now says that this is the reason.
  - job_packet.py now reports `duplicate path` when two --files entries differ only by Unicode normalization form, instead of failing later with a raw 'File exists' error on macOS.
  - On Linux and macOS, job_packet.py now fails instead of silently replacing an empty --out directory that appears while the job is being built, matching the behaviour on Windows.
  - The lane.py help text now also shows Linux and macOS examples that use python3 and POSIX paths, alongside the existing Windows examples.
  - On Linux, a failed `lane.py open` no longer waits 10 s, reports the holder as not confirmed stopped, or leaves LIVE.json behind when the killed holder processes remain only as uncollected zombies (for example in a container whose first process does not reap).
  - Reopening a closed lane no longer fails with "lane belongs to another root" when the same root folder is given with different letter case on a case-insensitive volume such as macOS.
  - `lane.py check` no longer hangs when a finding names a named pipe or other non-regular file inside the root; the row is reported as not confirmed, as a missing file is.
  - On Linux and macOS, `lane.py close` now recognises a dead holder whose process id has been reused by a later process, so it gives the remove-LIVE.json advice instead of waiting 60 s on every attempt.
  - lane.py close (and open with the lane inside the root) no longer crashes with a TypeError on Python older than 3.10, where Path.write_text does not accept newline.
  - Keyword ranking now normalises text to NFC before tokenising, so accented file and folder names listed in decomposed form on macOS match the same words typed in a report.
  - A leading ~ in --model-dir, PREFETCH_MODEL_DIR and PREFETCH_MODEL_PLACES is now expanded to the home folder, so a model there is found when the shell did not expand it.
  - The vector cache now keys a model stored as `Model.onnx` or `Tokenizer.json` on a case-insensitive file system by its content, so touching or re-copying the same model no longer discards the cached vectors.
  - The vector cache is no longer discarded when macOS writes .DS_Store or ._* metadata files into the model folder.
  - On Linux and macOS a permission error while replacing a packet or vector-cache file is now reported at once instead of after about a second of pointless retries; Windows still retries.
  - The vector cache's temporary file now has a random part in its name, so runs with the same PID in different containers or on different hosts sharing one --vector-cache folder no longer overwrite each other's file.
  - The vector cache now removes its own temporary files older than an hour when it saves, so a run killed by SIGTERM, SIGHUP or a hard stop no longer leaves large .tmp files in the --vector-cache folder for good.
  - The fastest-device choice is now kept in a per-user file under ~/.cache/prefetch/devices when the model folder cannot be written, so a read-only model folder no longer makes every run time every device again.
  - meaning_packet.py no longer crashes with a TypeError when writing a packet on Python 3.9, where Path.write_text has no newline argument.
  - A report inside the project is now left out of its own packet's index even when its path or --root is typed in a different letter case on a case-insensitive volume (macOS).
  - --live-index no longer refuses a holder whose root is the same folder as --root written with a different spelling or letter case.
  - On Linux and macOS, --probe now advises installing plain onnxruntime (or onnxruntime-gpu on Linux with NVIDIA) via python3 -m pip instead of the Windows-only onnxruntime-directml package.
  - A brief that names a file in decomposed Unicode form (a letter followed by a combining accent, as `ls` and Finder give it) now has that file found instead of being refused or split into fragments.
  - On volumes that ignore case or Unicode form, a file the brief names with a different spelling is now shown once under its on-disk path and is no longer repeated under the tests heading or double-counted.
  - A test file that cannot be read (for example one left root-owned by a docker or sudo run) is now skipped when collecting test mentions instead of failing every packet for that root.
  - packet.py now gives its temporary file a random name, so two runs with the same process ID in different containers sharing a folder can no longer overwrite or steal each other's packet.
  - A read-only packet is now refused on Linux and macOS even when the tool runs as root, instead of being silently replaced.
  - When the packet's output path is the brief itself (for example a brief named prefetch.md on a case-insensitive volume), packet.py now says so and suggests --out instead of reporting that the file is not a packet it wrote.
  - prefetch.py no longer crashes with a traceback on Python 3.8, where str.removeprefix and ThreadPoolExecutor.shutdown(cancel_futures=...) do not exist.
  - prefetch.py now stops quietly with exit status 141, instead of printing a traceback and waiting for unfinished requests, when the reader of its output closes the pipe (for example `| head -n 1`).
  - `questions.py pack` now finds packets whose `.md` extension is upper- or mixed-case on Linux and macOS as it already did on Windows, and ignores macOS `._*` AppleDouble sidecar files instead of aborting on them.
  - `questions.py pack` no longer fails with a TypeError on Python 3.9 (such as the stock macOS python3), because the batch input is now written as UTF-8 bytes instead of using the `newline=` argument added to `Path.write_text` in Python 3.10.
  - Reservation.append() no longer crashes with AttributeError on Linux and macOS (or when the append handle could not be reserved); it now appends the record to the file without a lock.
  - On macOS, shard and manifest writes now use F_FULLFSYNC (falling back to fsync where it is unavailable) so a power cut after a merge cannot lose vectors the manifest lists.
  - The plugin description now says that keeping a project in RAM needs an optional local model and its runtime.
  - README: the first step now gives the clone command and says when to type `python3` in place of `python`.
  - The skill page says the paths in its example commands are placeholders and asks for full paths.
  - The skill's search example now uses `--keywords-only`, so the first search runs without local embeddings.
  - The full guide's code packet prompt line now names the packet's path and is only for agents that can open files. A reader with no tools gets the packet in its prompt.
  - The full guide tells agents to ask the user before `lane.py open`, and says `held` and `live` must both be true before continuing.
  - The GitHub guide no longer suggests a smaller page size for an oversized `--paginate` read, because the cap counts all pages together.
  - The local Git guide says to run its Bash example as a file, because its `exit 1` closes an interactive shell.
  - The Bash example in the local Git guide now stops with `git show failed` when `git show` returns fewer subjects than commits. It used to print blank subjects with no error.
  - The meaning packets guide says to use `python3` on macOS as well as Linux, and states plainly why reports, packets and jobs stay outside the project.
  - The meaning packets guide now lists `--vector-cache` among the flags to leave out of a `--live-index` run.
  - Meaning packets guide: says to group implementation questions only, because `questions.py check` gives exit 1 for an answer that cites a test or manual.
  - bridge.py now reports a malformed answer from the holder as `unexpected answer from the holder: ...` with exit 4, instead of printing the usage text and exiting 2; mistyped numeric arguments still exit 2.
  - The "invalid or missing input file" error now names the file that was rejected, so a missing wide packet or results.jsonl can be identified.
  - The quote check now reports a cited PHP `#` comment line, or a line starting with `<!--` in a .vue, .svelte or .html file, as non_code_citation instead of quote_checked, while PHP `#[...]` attributes still count as code.
  - Grouped answer checking now accepts a JSON array that has a leading BOM or sits inside a single enclosing code fence, instead of marking the whole batch invalid.
  - `questions.py check` now gives a separate invalid reason for a quote not shown in the packet, a file not found under --root, a cited file that is not code, and a source line changed since packing, instead of one combined message.
  - An index is no longer refused as belonging to another root when a macOS user types the same folder in another letter case.
  - `meaning_packet.py` falls back to another model or to keywords when `onnxruntime` is installed but does not load. It used to crash with `--device auto`.
  - The holder no longer reports a free fixed port as in use when its start-up probe on Linux happens to connect to itself.
  - `count.py build` removes a `STOP` file left from an earlier stop, as `index.py build` already did. The next count used to stop at once.

  </details>

## 1.10.0

- Number packet lines as git does: a form feed, `\x1c` to `\x1e`, `\x85`, U+2028 or U+2029 inside a line no longer shifts later line numbers. Packets, the grouped check and the live index now agree. A file that ends lines with a lone CR is one line.
- A report that matches no keyword in the project gets a `no_match` row and no packet, with or without `--code-first`. It used to get an ordinary packet of unrelated code.
- Fill a packet's left-over space with later ranked chunks that fit. On 24 fixed questions the target line was in 13, 19 and 22 packets at 4,000, 8,000 and 24,000 bytes. Before this change it was in 12, 18 and 22.
- `questions.py check` gives `non_code_citation` and exit 1 when a quote is a test, manual, comment or docstring line. `#` counts as a comment only in hash-comment languages. A decisive line over 240 characters can be checked.
- The live index: `/refresh` waits for a running refresh and then runs its own; a failing tick no longer kills the keeper threads, and status shows `keeper_error` and `last_refresh_age_seconds`; a second re-index of one file adds no duplicate rows; refresh skips `.git`, `node_modules` and the other skipped folders instead of walking them; `lane.py close` no longer re-embeds before stopping.
- `prefetch.py` refuses `{owner}`-style placeholders before `gh` runs, and its default overall deadline is 110 seconds so it ends inside a 120 second tool limit.
- `lane.py open` that gives up on the holder, or is interrupted, now stops the holder itself and not only its `keep` parent. `why_not_held` says it was stopped only when every process is confirmed gone, and names any that is not.
- A kill while the index is being saved no longer leaves a file marked done without its vectors: `manifest.json` is written before `files.jsonl`. Loading an index already damaged this way drops those records so the files are indexed again, and a leftover shard file no longer blocks a reserved holder from saving.
- After a failed manifest write, the save step writes the manifest again before the next batch of file records. A batch of 200 could reach `files.jsonl` before its shard was listed, and those files were then indexed again.
- Meaning packets show each source line once, with or without `--code-first`. Overlapping chunks used to repeat their 10 shared lines, and the freed space now goes to later ranked chunks, from the local ranking and from `--live-index` alike.
- When a GitHub rate limit is spent, `prefetch.py` asks `gh` for the reset time and shares the answer across workers. After three lookups that fail or show nothing spent, it stops asking. It waits only if the reset fits inside `--deadline`. Otherwise it stops at once, names the reset time in UTC and marks rows still queued `Not requested.` A secondary limit waits 60 seconds once if that fits. A spent search limit does not stop ordinary reads. Before this release it slept 2, 4 and 8 seconds on every read.
- `meaning_packet.py` no longer embeds the project for a report that cannot get a packet (empty, protected output or too long). New opt-in `--vector-cache DIR` keeps vectors between one-off runs and embeds only new, changed or moved chunks. An empty `DIR`, or one inside the project, is refused with exit 2. In a measured second run it embedded 2 texts in place of 372 and wrote identical packets.
- A small reindex no longer copies the whole vector matrix while holding the lock: the array keeps spare rows and grows outside the lock. Sixteen small trailing shards are merged into one, so repeated small reindexes stop piling up shard files. The new shards and the manifest are flushed to the disk before the old files are removed.
- `prefetch.py --paginate` without `--jq` returns object pages, such as `actions/runs`, as a list of pages even when there is only one. One page used to come back as a bare object.
- The GitHub guide runs a batch directly. The separate login check and two trial reads before it are gone.
- The full guide's GitHub example reads pull request states, and points to local Git for commit metadata already in a clone.
- A review of every function, one builder and one reviewer for each finding, fixed 86 faults. Each code fix has a test that failed before it.

  <details><summary>The 86 fixes</summary>

  - `count.py` skips Windows junctions on Python 3.10 and 3.11 too. It used to walk into them and report their files as extra copies.
  - `count.py build` keeps the hashes it makes while tuning, so no file is read twice. A build of 2,362 small files took about 1.0 s in place of 1.6 s.
  - `count.py build --threads auto` times each reader count on the same mix of files. Small files at the start of a tree no longer make it pick one reader.
  - `count.py build` checks `--seconds` and the STOP file before each file, tuning included, and prints the meter inside a batch. Files already being read are finished and saved.
  - A second `count.py build` on an index in use is refused with exit 2. Two overlapping builds could lose hash records. The lock ends with the process, so a killed build leaves nothing to clean up.
  - `count.py report` no longer rescans a whole copy group for each member. 5,000 copies in one folder took 0.14 s in place of 7.1 s.
  - `folder_packet.py` counts folders it cannot list and files it cannot measure in `unreadable_skipped` and names the first three. It used to say it had shown everything.
  - `folder_packet.py` shows file names that UTF-8 cannot write as escapes. One such name used to fail the whole folder.
  - `folder_packet.py` leaves its own packets in `--out-dir` out of the scan, so a rerun gives the same packet when `--out-dir` is inside the folder.
  - `folder_packet.py` gives every folder in a run its own file: a name still taken, ignoring case, gains `-2`, `-3` and so on. One packet used to replace another while both rows said `ok`.
  - `folder_packet.py`, `meaning_packet.py` and `index.py build` scan a folder with one system call per file in place of two.
  - `prefetch.py` refuses the older `:owner`, `:repo` and `:branch` placeholders, which `gh` also fills from the current folder. Write a literal colon there as `%3A`.
  - `prefetch.py --jq` keeps text that starts like an HTML page, such as an issue body or an HTML file. It used to fail the row.
  - When a rate-limit wait would reach `--deadline`, the `prefetch.py` row fails at once with `gh`'s own error and exit code. It used to sleep until the deadline and report exit 124.
  - A slow rate-limit lookup in `prefetch.py` no longer holds up rows that count against other limits.
  - `prefetch.py --deadline inf`, or any very large value, now means about 23 days. It used to end in a traceback with no rows.
  - A `prefetch.py` list-file filter containing a NUL character fails only its own row. It used to lose the whole batch.
  - Ctrl-C stops `prefetch.py` within about a second, with exit 130 and no further requests. It used to wait for sleeping workers, which then called `gh` again.
  - `find` reports and counts every matching line, not only the first in each chunk.
  - A refresh no longer drops files from the index because their folder could not be listed. If the project folder cannot be reached, the refresh fails and the index is kept.
  - `lines` no longer calls a changed file re-read when it could not be read, and `lines` and `confirm` say when an indexed file is no longer on disk.
  - On Windows, a path typed in another letter case no longer creates a second record of the file.
  - Indexed files in folders such as `Venv`, which differ only in case from a skipped folder, can be confirmed.
  - The holder answers internal failures with a JSON error (500) and refuses a negative Content-Length (400).
  - `holder.py` with a port in use exits 2 before it loads the index, and `keep` no longer restarts it for ever.
  - Stopping the holder no longer cuts a running write, still counts as a stop when the last write fails, and leaves another holder's `LIVE.json` alone.
  - `LIVE.json` is created readable by its owner only (POSIX), and cannot reappear after a force-shut.
  - `copies` says when the count index has no current hash of the file.
  - The size limit of a batch answer counts bytes, not characters.
  - Faster holder: large refreshes collect new chunks in linear time, large projects keep their chunk list between questions, and word counts survive an edit.
  - `lane.py close` reports an unwritable page or a damaged `LIVE.json` as JSON with exit 7, and refuses a foreign holder before it walks the root or writes the page.
  - `lane.py close` checks on Windows that the holder process has gone even when `LIVE.json` is already absent, and is not misled by a reused process id.
  - `lane.py close` says at once when the holder is dead and only its notice is left (still exit 7), instead of waiting 60 seconds, and returns about 0.3 s sooner after a normal stop.
  - The closing page shows at most 200 verdicts and 300 characters of each; the JSON output keeps them all.
  - `lane.py open` stops the holder it started when `LANE.json` cannot be written, and retries for about a second while another chat reads that file.
  - A second `lane.py open` of a lane that is still being opened is refused with exit 3.
  - A damaged `LANE.json` gives a JSON error with exit 4 instead of a traceback; one saved with a BOM is read.
  - A damaged `LIVE.json` no longer crashes `check`, `changed` or `status`.
  - `lane.py check` and `compare` no longer drop rows for files whose name starts with `#`.
  - The disk check refuses a secret reached through a link or a trailing dot or space in the name.
  - `lane.py check` never overwrites another check's default output file, and keeps its results in the JSON when `--out` cannot be written (exit 7).
  - `lane.py check` is about 3 to 4 times faster through the holder and about 5 to 10 times faster from disk for 500 findings.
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
  - `packet.py` refuses to write a packet over the brief it was built from.
  - An interrupted or failed packet write normally leaves the earlier packet whole.
  - A link that leads back to itself is reported as not found and no longer stops the batch.
  - A raw U+2028, U+2029 or U+0085 inside a JSON string no longer breaks a list-file line.
  - Quote checks no longer accept `1,000` inside `1,000,000`, `000` inside `1,000`, `3.` inside `3.5` or `.5` inside `1.5`.
  - `bridge.py` starts in about half the time (151 ms to 75 ms per call) and never sends its request or token through a proxy.
  - `bridge.py` exits 3 with `"live": false` when `LIVE.json` or the holder's answer is broken. It used to print its usage text or a traceback.
  - `bridge.py` refuses extra arguments with exit 2, so a quote the shell split up is never confirmed in part. A flag name such as `--limit` can now be the text to find or confirm.
  - On the CPU, the live index embeds only the real rows of a batch. One short question took 20 ms instead of 429 ms, with identical vectors.
  - `embed.card_memory()` reports the first card on a computer with several NVIDIA cards.
  - `questions.py check` gives `non_code_citation` for lines inside a Python docstring or a `/* */` comment, for `#[` and `#!` comments in hash-comment languages, and for line comments in SQL, Lua, Haskell, Clojure and Erlang.
  - `questions.py check` accepts a receipt that holds U+2028, U+2029 or U+0085.
  - `job_packet.py` works when the project or output is below a folder such as `.cache` or `node_modules`, or below a link such as `/tmp` on macOS. Folders for secrets are still refused.
  - `job_packet.py` refuses a file or folder swapped for a link after the check, an output inside the project under another spelling, and on Windows a path whose letter case differs from the disk. A failed run removes the folders it made.
  - With `--reserve`, the `reserved` notes name each index file that could not be reserved, with the Windows error.
  - `reservation.blocked()` no longer creates the file it tests.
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
- **Faster on the graphics card:** chunks are padded by length bucket (64, 128, 256, 512) in place of always 512. The index sets its token budget by chunk size: 4,096 for chunks of 256 tokens or fewer, 8,192 for longer chunks.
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
