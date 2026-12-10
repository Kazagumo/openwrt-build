# Feeds

`lib/openwrt/feeds.py` owns `feeds.conf`, `scripts/feeds` invocations and the
package indexes OpenWrt produces.

## Declarations

`Feed(name, url, commit=, branch=, type=, src=)` (`:51-150`):

- `name` must match `[A-Za-z0-9_]+`; `openwrt_local` is reserved
  (`_validate_feed_name`).
- `commit` and `branch` are mutually exclusive; both are rejected for
  `src-link` feeds.
- `Feed.local(name, path)` is the `src-link` helper; the path is validated when
  `feeds.conf` is written, so an earlier step may create it.

`Feeds.write_conf` (`:473-530`) always regenerates `feeds.conf` from the
declarations; with no declarations it preserves the existing file, dropping only
a stale `openwrt_local` line. It writes through `<path>.tmp` + `os.replace`.

## Update and Verification

`Feeds.update` (`:558-582`):

1. `reset_modified_feeds()` — only for `src-git` feeds that declare `src` and
   whose worktree is dirty: `git reset --hard` + `git clean -fd`
   (`:611-647`). Rationale: a patched checkout makes `git pull --ff-only` fail
   as soon as upstream touches the same file; the modifications are re-applied
   afterwards, so the reset loses nothing. `src-link` feeds are user-owned and
   are never reset.
2. `switch_branches()` — existing checkouts are moved to the declared branch
   before update, so `git pull` fast-forwards the right branch.
3. `scripts/feeds update -a` — **every** declared feed is updated, including
   feeds no package references. A non-zero exit is `recoverable`
   (`:579`), except when the script is missing (`fatal`).

`verify_commits` (`:648-686`) then checks the pinned `^<commit>` entries from
`feeds.conf` and the declared branches; both mismatches are `fatal`, never
silently retried.

## Modifying a Feed Checkout

`Feed(src=PackageSourceCode())` applies package-style actions to the checkout
after update and before packages are installed:

- `feed_source_steps` (`:164-208`) expands one **unscoped** verification step per
  feed plus one scoped step per action.
- The verification step exists because the executor creates a step's scope
  directory before running it; without the check a missing checkout would be
  created empty (see `core/executor.md`).
- `feed_checkout_dir` (`:157-162`) resolves `src-link` feeds to their declared
  path and everything else to `<openwrt>/feeds/<name>`.
- `Feeds.source_steps()` and `Feeds.apply_sources(ctx)` (`:595-610`) expose the
  same steps for programmatic use.

Ordering in `OpenWrt` (`lib/openwrt/target.py:136-168`): 更新Feeds →
修改Feeds源码 → 校验Feeds提交 → 安装Feeds包. Patching after `feeds install`
would leave the installed symlink pointing at unpatched files.

## Package Indexes

- `PackageIndex.load` (`:260-320`) parses `Source-Makefile:` / `Package:` /
  `Provides:` / `Build-Variant:` / `Default-Variant:` blocks terminated by `@@`.
  Feed membership is derived from the `Source-Makefile` path
  (`_feed_from_source`), never from the directory the file happens to be in.
- `_parse_provides` (`:220-235`) drops `@abi` markers and version constraints;
  only installable names remain.
- `PackageIndex.select` (`:333-399`): a concrete name wins; a virtual name is
  accepted only when every provider shares one source Makefile, preferring the
  declared default variant. Ambiguity raises `PackageLookupError` with the
  candidate names.
- `Feeds.check_install` (`:696-726`) collects **all** problems before any
  install runs, so a recipe with several stale names gets one complete message.
- `Feeds.packageinfo` (`:775-781`) reads `tmp/.packageinfo` and raises
  `FileNotFoundError` when `make -s prepare-tmpinfo` did not run.

## Real Usage

`airpi_ap3000m.py:74-84` clones honk into the `daeuniverse` feed checkout:

```python
Feed(
    name="daeuniverse",
    url="https://github.com/daeuniverse/openwrt-packages.git",
    branch="main",
    src=PackageSourceCode().fetchFromGithub(
        owner="daeuniverse", repo="honk", dest="honk/src",
    ),
)
```

A **non-empty** `dest` is required for a fetch: it lands inside the feed
checkout without touching the feed's own tree.

Anti-patterns:

- Calling `scripts/feeds install -a`; only declared packages are installed.
- Deriving feed membership from paths outside `Source-Makefile`.
- Deleting core package directories to override them (use the `src-link` feed).

## Verification

```bash
python3 -m unittest tests.test_feeds -q
```