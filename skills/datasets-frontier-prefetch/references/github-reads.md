# GitHub reads with prefetch

Use [prefetch.py](../scripts/prefetch.py) to batch live, read-only GitHub REST requests through your existing `gh` login. A local clone cannot prove what GitHub holds now, such as a branch head or pull request state. For immutable commit metadata already in a clone, use [local Git](local-git.md).

## Cost and authority

- The helper makes no model calls and sends only GET requests.
- `--help` is free and needs no network.
- Live reads need network permission and an existing `gh` login. They normally count towards that account's API limits.
- Read private repositories only when the task covers them and the account already has access.
- Get the user's approval before changing logins, tokens or permissions.
- The helper runs `gh` only from a folder that `PATH` lists by its full path. It ignores a `gh` file in the current folder, unless `PATH` lists that folder by its full path.

## Read a batch

Run commands from the skill folder. In a clone it is `skills/datasets-frontier-prefetch`. On Linux and macOS, use `python3` instead of `python`.

Run the batch directly. It needs no login check or trial read first, because each failed row carries `gh`'s own error.

```text
python -I -B scripts/prefetch.py --jq .name --first-line licenses/mit licenses/apache-2.0
```

- Write repository paths in full, such as `repos/OWNER/REPO/commits/REF`.
- Never use `{owner}`, `{repo}`, `:owner`, `:repo` or `:branch`. `gh` may fill them from the wrong local repository, so the helper refuses these five and any brace. Only a colon right before `owner`, `repo` or `branch` is refused: write it as `%3A`, as in `q=user%3Aowner`. Other colons are fine.
- Omit the leading slash. The helper refuses full URLs, `..` paths and GraphQL.
- `--first-line` keeps only the first line of each endpoint's filtered output. Leave it out when a filter yields several lines, such as `.[].name`. It needs a filter for every endpoint.
- `--jobs` accepts 1 to 16 and defaults to 8.
- If `gh` is missing, or every row fails with a login error or HTTP 401, stop and tell the user. Do not ask for a token.
- `gh auth status` can confirm a login failure. Keep its output private because it can show account details.

For long batches, use a list file, because a huge argument list can pass the Windows command-line limit of about 32,767 characters.

- Create `reads.txt` with one endpoint per line.
- Save it as UTF-8, or as UTF-16 with a byte order mark.
- To give one line its own filter, write the endpoint, then a real tab character, then the filter. That filter replaces `--jq` for that line.

```text
python -I -B scripts/prefetch.py --jq .name --list-file reads.txt
```

## Fetch every page

```text
python -I -B scripts/prefetch.py --paginate --jq ".[].key" "licenses?per_page=5"
```

- Without `--paginate`, a list endpoint returns one page.
- With `--jq`, the filter runs on each page. Without it, the helper merges array pages into one list. Object pages, such as those from `actions/runs`, come back as a list of pages, even when there is only one.
- The helper refuses `--paginate` with `--first-line`.

## Quote filters in PowerShell

- Prefer filters without inner double quotes.
- Put single quotes around filters that contain string literals.
- Read `$PSVersionTable.PSVersion` first, because the rule for inner double quotes depends on it. In PowerShell 7.2 and earlier, including 5.1, escape them as `\"`.

```powershell
python -I -B scripts/prefetch.py --jq '.[] | select(.key == \"mit\") | .name' licenses
```

- In PowerShell 7.3 or later with default settings, and in bash, omit those backslashes.
- Pass an array as `@paths` in PowerShell or `"${paths[@]}"` in bash.

## Know the limits

- When a rate limit is spent, the helper reads the free `rate_limit` endpoint and shares the answer across the batch. It waits for the reset only if that fits inside `--deadline`. Otherwise it stops at once, and each `error` names the reset time in UTC.
- `Not requested.` in an `error` means the helper made no call for that row, because the limit was already known to be spent or paused.
- A secondary rate limit has no reset time that `gh` can show. If the reply states no Retry-After, the helper waits 60 seconds once if that fits, or stops at once.
- When a rate-limited reply states a Retry-After, the helper follows it, up to 60 seconds of waiting per endpoint. If that wait would reach `--deadline`, the row fails at once with `gh`'s own error.
- If a primary limit's reset time cannot be found, the helper retries up to three times, after 2, 4 and 8 seconds, while the wait fits inside `--deadline`. It does not retry other errors, such as HTTP 502.
- `--max-bytes` defaults to 1,000,000 per endpoint, and 0 removes the cap. It checks output after filtering and joins all pages, so it does not limit download traffic.
- Each `gh` call stops after 90 seconds, except a `--paginate` call, which only `--deadline` stops.
- `--deadline` stops the batch after 110 seconds by default. Keep it below your shell tool's timeout.
- `--jsonl` prints rows as they finish, so finished rows survive a kill. Use `index` to restore input order.

## Read the result

Check `$LASTEXITCODE` in PowerShell or `$?` in bash straight after the command.

- Exit 0 means every row succeeded.
- Exit 1 usually means at least one row failed. Read each row's `error` and keep the good rows.
- Exit 2 means the helper rejected the input or could not find `gh`. It sent no requests.
- Row exit 124 is a row's own exit code, not the command's. It means that row timed out. If its `error` names `--deadline`, retry only the unfinished rows.
- If a timeout `error` says 90 seconds, narrow that row's query, for example with `state`, `since` or a filter.
- If the error names a reset time, run the failed rows again after it and no sooner. If your session cannot wait until then, stop and report the failed rows and the reset time to the user.
- HTTP 404 can mean a missing item or no access.
- An oversized response fails with its size in `bytes`. Narrow the filter first. Without `--paginate`, a smaller `per_page` also helps. With `--paginate`, the cap counts all pages together, so raise `--max-bytes` instead.
- HTML or invalid JSON fails the row. Check for a proxy or a non-JSON endpoint. Text from a `--jq` filter may start like HTML and is kept.
- A `note` marks empty output, and a `warning` marks replaced bytes. Check both, even when `ok` is true.
- When you read one pull request, issue or commit, check that its own number or SHA, if the row shows it, matches your endpoint. If you asked by branch or tag name, expect a SHA that is not in your endpoint.
- Retry a row once when its error has no rule above, such as HTTP 502. If it fails again, report the endpoint and error. Do not substitute local data.

## Before calling anything missing

- Say where you looked.
- Open every relevant folder and read every page of a listing to the end (`--paginate`). The item may be in the part not yet read.
- When the task names one repository, look there first. If the item is missing, say "not in that repository". Then, or when the task names no repository, widen the search to the owner's public repositories and any private one the task covers, because what one checkout lacks can be live in another. List the public ones with `--paginate "users/OWNER/repos?per_page=100"` and search each with `search/code?q=TERM+repo%3AOWNER%2FREPO` through the helper. Do not add `is:public` to a code search: it returns nothing, with no error. Ask before reading any other private repository.
- Read across all branches, not only main, because unmerged work often sits on draft branches, and `search/code` covers only the default branch. List them with `--paginate --jq ".[].name" "repos/OWNER/REPO/branches?per_page=100"`, then read the path on each one with `repos/OWNER/REPO/contents/PATH?ref=BRANCH`, all in one batch. Name the branches you read in the report, and any you left unread.
