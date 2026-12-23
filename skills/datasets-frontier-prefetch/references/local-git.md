# Commit metadata from local Git

To see how one piece of code changed lately, use [`packet.py --for job`](packets.md#everything-a-job-needs) instead: it searches the history of that code and shows the changed lines. This page is for a list of commits you already have.

For commit data that never changes, such as the subject line, use the requested checkout when it contains the commits. Do not start with `git show` over all the input IDs. Step 2 runs it with `--no-pager`, and only on the unique IDs that step 1 found to be commits. That avoids four problems with `git show`.

- It drops repeated IDs.
- One missing ID fails the whole command (exit 128, no output at all).
- A tree, blob or tag ID prints its raw content.
- In a terminal session it opens a scrolling viewer and waits for a key, so an agent hangs. `--no-pager` stops this.

Set `GIT_NO_LAZY_FETCH=1` in the environment. Leave out the `--no-lazy-fetch` option, because git before 2.44 rejects it. Git 2.45 and later then fetch nothing from a promisor remote. On older git in a partial clone, a missing object can still be fetched, so check first: run `git --version`, then `git -C <checkout> config --get-regexp 'remote\..*\.promisor'`. If git is older than 2.45 and the check prints a line, do not run the steps below. Report the IDs as a gap, or read them from GitHub when that is in scope.

1. Run `git cat-file --batch-check` over every input ID. It prints one line per input, in input order and with duplicates kept. Each line reads `<id> <type> <size>` or `<id> missing`.
2. Run one `git --no-pager show` over the unique IDs whose type is `commit`. With the flags in the examples below, it prints one line per commit: full ID, tab, subject. Map each ID to its subject.
3. Rebuild the result in input order, with duplicates. On a local-only task, report each `missing` ID or non-commit type as a gap. When GitHub lookup is in scope, use it for those items and label each item's source.

Keep the repository intact. Do not run `git checkout`, `git switch`, `git fetch`, `git pull` or any other command that changes it.

Copy one of the two examples below; do not rebuild it from memory. Replace the checkout path and the IDs with your own values. Use full hexadecimal object IDs.

The first example needs Bash 4 or later. Check with `bash --version`; macOS ships 3.2. If yours is older, use the PowerShell example, or ask the user to install a newer Bash. On macOS with Homebrew, the command is `brew install bash`.

Save the Bash example as a file outside the checkout and run it with that Bash. Do not paste it into an interactive shell, because its `exit 1` closes that shell.

```bash
export GIT_NO_LAZY_FETCH=1
repo="<checkout>"
ids=("<full-id-1>" "<full-id-2>" "<full-id-1>")
mapfile -t info < <(printf '%s\n' "${ids[@]}" | git --no-replace-objects -C "$repo" cat-file --batch-check)
[ "${#info[@]}" -eq "${#ids[@]}" ] || { echo 'git cat-file failed' >&2; exit 1; }
mapfile -t commits < <(for l in "${info[@]}"; do read -r i t _ <<<"$l"; [ "$t" = commit ] && echo "$i"; done | sort -u)
declare -A subj
if [ "${#commits[@]}" -gt 0 ]; then
  while IFS=$'\t' read -r h s; do subj[$h]=$s; done < <(git --no-pager --no-replace-objects -C "$repo" show --no-patch --no-notes --no-show-signature --no-walk=unsorted --format='%H%x09%s' "${commits[@]}")
fi
[ "${#subj[@]}" -eq "${#commits[@]}" ] || { echo 'git show failed' >&2; exit 1; }
for l in "${info[@]}"; do
  read -r i t _ <<<"$l"
  if [ "$t" = commit ]; then printf '%s\t%s\n' "$i" "${subj[$i]}"; else printf '%s\t[%s]\n' "$i" "$t"; fi
done
```

```powershell
$env:GIT_NO_LAZY_FETCH = '1'
# git prints UTF-8; the console default code page garbles non-ASCII subjects
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$repo = '<checkout>'
$ids = @('<full-id-1>', '<full-id-2>', '<full-id-1>')
$info = @($ids | git --no-replace-objects -C $repo cat-file --batch-check)
if ($LASTEXITCODE -or $info.Count -ne $ids.Count) { throw 'git cat-file failed' }
$commits = @(for ($i = 0; $i -lt $ids.Count; $i++) { if ($info[$i].Split(' ')[1] -eq 'commit') { $ids[$i] } }) | Select-Object -Unique
$subj = @{}
if ($commits) {
    git --no-pager --no-replace-objects -C $repo show --no-patch --no-notes --no-show-signature --no-walk=unsorted --format='%H%x09%s' $commits |
        ForEach-Object { $h, $s = $_ -split "`t", 2; $subj[$h] = $s }
    if ($LASTEXITCODE) { throw 'git show failed' }
}
for ($i = 0; $i -lt $ids.Count; $i++) {
    $t = $info[$i].Split(' ')[1]
    if ($t -eq 'commit') { "$($ids[$i])`t$($subj[$ids[$i]])" } else { "$($ids[$i])`t[$t]" }
}
```
