# Process Contract

## One Entry Point

`lib/tools/run.run` (`lib/tools/run.py:21-67`) is the only place that calls
`subprocess.run`. It never raises for an ordinary failure:

| Situation | Return | How callers see it |
|-----------|--------|--------------------|
| executable missing (`OSError`) | code `127` (`RETURNCODE_MISSING`) | `error_detail` says "<program> is not available" |
| timeout | code `124` (`RETURNCODE_TIMEOUT`) | message includes `operation` and the seconds |
| non-zero exit | the real code | stderr, collapsed to one line |

`operation` is what appears in the timeout message; always pass a human label
(`"feeds update"`, `"cargo build honk-core"`).

`forward_stdout=True` inherits the terminal for long builds (`make -j`,
`feeds update`) while still capturing stderr.

## Reporting

`failure_reason` (`:88-116`) takes stderr, collapses whitespace and keeps the
**tail** (`DEFAULT_MAX_OUTPUT = 800`). `error_detail` (`:119-127`) wraps it as
`"<operation> failed: <reason>"`.

Two lessons from this repository:

- The tail-only truncation hid a C++ compile error behind unrelated warnings
  during the honk cruise. When a command can produce long output, pass a larger
  `max_output` and persist the full log
  (`honk/honk.py:_write_build_log`); do not rely on the default.
- Put the operation name in the message, never debug context that the caller
  already knows.

## Make

`lib/tools/make.py`:

- `find_make` (`:23-26`) prefers `gmake`, which is the only GNU make ≥ 4 on
  macOS.
- `run_make` (`:29-64`) prefixes `-s` unless `silent=False`, and returns a
  synthetic `127` result when make is absent (`missing_result`), so callers have
  the same single failure path.
- `gnu_make_env` (`:67-95`) yields an environment whose `PATH` maps `make` to
  GNU make; OpenWrt's `scripts/diffconfig.sh` shells out to plain `make`.
  `None` means "no GNU make", and callers must handle it
  (`lib/openwrt/config.py:309-313`).

## Downloads

`lib/tools/download.py`:

- `find_downloader` picks the first of `aria2c`, `wget`, `curl`
  (`DOWNLOADERS`); none available is `fatal` with the tried list.
- `download_file` (`:103-152`) downloads to `<dest>.partial`, verifies
  `sha256` when given, and only then `os.replace`s. A failed download or hash
  mismatch is `recoverable`; an invalid URL or missing tool is `fatal`.
- `filename_from_url` derives the local name, so a URL with a query string
  still lands on a sane filename.

## Git

- Always `run_git(...)` (`lib/tools/git.py:35-37`), never raw git calls.
- `git_error_detail` (`:40-42`) truncates to 300 characters.
- `fetch_repo` (`:158-219`) is the only way to materialise a source tree; it
  owns the atomic clone, origin check and ref fetch strategy.

## Anti-Patterns

- `shell=True` or building command strings by interpolation.
- Catching `subprocess.CalledProcessError`; `run` uses `check=False` on purpose.
- Printing command output instead of returning it in a `BuildResult` message.
- Retrying inside the adapter; retries belong to the executor.

## Verification

```bash
python3 -m unittest tests.test_tools_run tests.test_tools_make -q
```