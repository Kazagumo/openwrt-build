# Tooling Spec

`lib/tools/` is the only layer that touches the outside world: processes,
network, archives, filesystem mutations. Domain code calls these helpers and
converts their `BuildResult` into its own message.

## Pre-Development Checklist

- [ ] The new shell invocation goes through `lib/tools/run.run`, not
      `subprocess.run`.
- [ ] A missing executable and a timeout are reported through the shared codes.
- [ ] Network writes are atomic (`<dest>.partial` + `os.replace`).
- [ ] Archive members and paths are validated before writing.

## Quality Check

- [ ] `python3 -m unittest tests.test_tools_run tests.test_tools_git tests.test_tools_download tests.test_tools_archive tests.test_tools_copy tests.test_tools_patch tests.test_tools_make -q`
- [ ] `grep -rn "subprocess" lib/` shows only `lib/tools/run.py` (plus
      `lib/tools/make.py`/`download.py` importing helpers from it).

## Guidelines

| Guide | Content |
|-------|---------|
| [Process Contract](./process-contract.md) | `run.run`, 127/124, `error_detail`, make/downloader discovery |
| [Filesystem Safety](./filesystem.md) | relative dests, atomic writes, archive extraction, overlay copy |

## Files

- `lib/tools/run.py` — subprocess wrapper and error formatting
- `lib/tools/git.py` — `fetch_repo`, `switch_branch`, `head_commit`
- `lib/tools/make.py` — GNU make discovery, `run_make`, `gnu_make_env`
- `lib/tools/download.py` — aria2c/wget/curl selection, sha256, atomic replace
- `lib/tools/archive.py` — zip/tar extraction with path validation
- `lib/tools/copy.py` — `copy_tree_overlay`, `remove_path`
- `lib/tools/patch.py` — `list_patch_files`, `apply_patch_file`, `is_applied`