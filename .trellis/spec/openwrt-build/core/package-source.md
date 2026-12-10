# Package Source

`PackageSourceCode` (`lib/package.py:116-330`) is the declarative source
preparation vocabulary: fetch, copy, patch, download. Recipes compose it and
the framework expands it into `Step`s.

## Available Actions

| Action | Effect | Notes |
|--------|--------|-------|
| `fetchFromGit(url, dest=None, commit/tag=)` | clone/fetch a repo | `dest=None` derives the directory from the URL |
| `fetchFromGithub(owner, repo, dest=None, rev=)` | same, GitHub URL | `rev` is used as both commit and tag |
| `fetchUrl(url, dest="", filename=, sha256=)` | download one file | never unpacked |
| `fetchFromZip(url, dest="", sha256=)` | download + extract + overlay | zip/tar; archive removed afterwards |
| `copyFiles(source, dest="")` | copy file or tree into the build dir | overlay semantics |
| `applyPatches(patch, dest="")` | apply a file or a directory of patches | skips already-applied patches |

Dests are **build-relative** and validated by `_relative_dest`
(`lib/package.py:32-60`): absolute paths, `..` escapes and leading `-` are
rejected at declaration time. An empty dest means the current build directory.

`getActions()` returns the recorded steps; `getDest()` returns the first fetch
destination and is what `OpenWrt._root` and `HonkBuilder` use to locate the
tree.

## Idempotency

Builds rerun in place, so every action must be repeatable:

- `fetch_repo` (`lib/tools/git.py:158-219`) clones into `<dest>.partial`, renames
  atomically, and treats an existing repo with the same origin as a fetch +
  forced checkout. A different origin is removed with a warning.
- `applyPatches` skips patches that already apply in reverse
  (`is_applied`, `lib/tools/patch.py:49-60`), so a second build is a no-op.
- `copyFiles` uses `copy_tree_overlay` (`lib/tools/copy.py:17`).

Never write a "do not run twice" guard based on a stamp file when the action
itself can be made idempotent.

## Failure Semantics

Each action returns a `BuildResult` and names the operation:

```python
return BuildResult.fatal(f"{operation} failed: destination is not a directory")
```

Keep that shape: `<verb> <subject> failed on <detail>`. `lib/package.py:303-327`
is the reference implementation.

## Reuse Beyond Packages

The same actions are reused by:

- `OpenWrt(config=...)` — seed config staging
  (`lib/openwrt/target.py:360-386`)
- local packages and override packages (`lib/openwrt/target.py:604-614`,
  `:693-701`)
- `Feed(src=...)` — modifications to a feed checkout after `feeds update`
  (`lib/openwrt/feeds.py:164-208`)

When you reuse them, remember the actions run **relative to the step scope**,
not relative to the repository.

Anti-pattern specific to feeds: `fetchFromGit(dest="")` inside `Feed(src=...)`
would replace the feed checkout. Feeds are already a git repo with their own
origin; use copy/patch/download actions instead.

## Anti-Patterns

- Doing IO at declaration time (e.g. `os.path.exists` in the builder to decide
  whether to add an action). Existence is checked when the step runs; otherwise
  `--dry-run` and reruns behave differently from the real build.
- Adding an absolute `dest`.
- Hiding a retry loop inside the action.

## Verification

```bash
python3 -m unittest tests.test_package tests.test_tools_git tests.test_tools_patch -q
```