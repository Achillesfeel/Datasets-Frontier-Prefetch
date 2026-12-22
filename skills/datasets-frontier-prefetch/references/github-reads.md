# GitHub reads with prefetch

Use [prefetch.py](../scripts/prefetch.py) to batch live, read-only GitHub REST requests through your existing `gh` login. A local clone cannot prove what GitHub holds now.

## Cost and authority

- The helper makes no model calls and sends only GET requests.
- `--help` is free and needs no network.
- Live reads need network permission and an existing `gh` login. They normally count towards that account's API limits.
- Read private repositories only when the task covers them and the account already has access.
- Get the user's approval before changing logins, tokens or permissions.
- The helper runs `gh` only from an absolute `PATH` entry. It does not search the current folder unless its absolute path appears there.

## Check the login

Run commands from the skill folder. In a clone it is `skills/datasets-frontier-prefetch`. On Linux, use `python3` instead of `python`.

```text
gh auth status
```

- Continue only if it exits 0.
- Stop and tell the user if `gh` is missing or logged out. Do not ask for a token.
- Keep its output private because it can show account details.

## Start with one read

```text
python -I -B scripts/prefetch.py --jobs 1 --jq .resources.core.remaining rate_limit
```

- Expect exit 0 and one row with `"ok": true` and a number as text in `data`.
- Next, try one endpoint the task needs, then broaden.

## Read a batch

```text
python -I -B scripts/prefetch.py --jq .name --first-line licenses/mit licenses/apache-2.0
```

- Write repository paths in full, such as `repos/OWNER/REPO/commits/REF`.
- Never use `{owner}` or `{repo}`. `gh` may fill them from the wrong local repository.
- Omit the leading slash. The helper refuses full URLs, `..` paths and GraphQL.
- `--first-line` needs a filter for every endpoint.
- `--jobs` accepts 1 to 16 and defaults to 8.

For long batches, use a list file, because a huge argument list can pass the Windows command-line limit of about 32,767 characters. Create `reads.txt` in UTF-8, or UTF-16 with a byte order mark, with one endpoint per line. Add a real tab and a filter to override `--jq` for that line.

```text
python -I -B scripts/prefetch.py --jq .name --list-file reads.txt
```

## Fetch every page

```text
python -I -B scripts/prefetch.py --paginate --jq ".[].key" "licenses?per_page=5"
```

- Without `--paginate`, a list endpoint returns one page.
- With `--jq`, the filter runs on each page. Without it, the helper merges array pages.
- The helper refuses `--paginate` with `--first-line`.

## Quote filters in PowerShell

- Prefer filters without inner double quotes.
- Put single quotes around filters that contain string literals.
- In PowerShell 7.2 and earlier, including 5.1, escape inner double quotes as `\"`.

```powershell
python -I -B scripts/prefetch.py --jq '.[] | select(.key == \"mit\") | .name' licenses
```

- In PowerShell 7.3 or later with default settings, and in bash, omit those backslashes.
- Pass an array as `@paths` in PowerShell or `"${paths[@]}"` in bash.

## Know the limits

- The helper retries rate-limited requests up to three times, with at most 60 seconds of waiting per endpoint. It follows a stated Retry-After within that cap.
- `--max-bytes` defaults to 1,000,000 per endpoint, and 0 removes the cap. It checks output after filtering and joins all pages, so it does not limit download traffic.
- Each `gh` call stops after 90 seconds. `--deadline` stops the batch after 300 seconds by default.
- `--jsonl` prints rows as they finish. Use `index` to restore input order.

## Read the result

Check `$LASTEXITCODE` in PowerShell or `$?` in bash straight after the command.

- Exit 0 means every row succeeded.
- Exit 1 usually means at least one row failed. Read each row's `error` and keep the good rows.
- Exit 2 means the helper rejected the input or could not find `gh`. It sent no requests.
- Row exit 124 means a timeout. Retry fewer endpoints.
- HTTP 404 can mean a missing item or no access.
- An oversized response fails with its size in `bytes`. Narrow the filter or page size first.
- HTML or invalid JSON fails the row. Check for a proxy or a non-JSON endpoint.
- A `note` marks empty output, and a `warning` marks replaced bytes. Check both, even when `ok` is true.
- Match returned IDs to your request before relying on them.
- If a read still fails, report the endpoint and error. Do not substitute local data.

## Before calling anything missing

- Say where you looked.
- Open every relevant folder and read every page of a listing to the end (`--paginate`). The item may be in the part not yet read.
- When the task names one repository, look there, report "not in that repository" and leave a wider search to the user. When it names none, widen the search to the owner's other repositories (`gh api search/code` with a `user:OWNER` qualifier), because what one checkout lacks can be live in another.
- Read across all branches, not only main, because unmerged work often sits on draft branches.
