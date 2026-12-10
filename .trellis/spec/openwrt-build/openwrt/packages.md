# Packages

`lib/openwrt/package.py` declares what must end up in `tmp/.packageinfo`;
`lib/openwrt/target.py:719-798` enforces it after the index exists.

## Kinds

`OpenWrtPackage.kind` (`lib/openwrt/package.py:153-161`) is derived from the
arguments, in this order:

| kind | declared with | resolution source |
|------|---------------|-------------------|
| `manual` | `path=...` | `package/<name>/Makefile` (or `package/feeds/openwrt_local/...` when `override=True`) |
| `source` | `src=PackageSourceCode()` | same as manual |
| `feed` | `feed="<feed>"` | must resolve inside that feed |
| `auto` | bare name | core or any installed feed |

`src`, `path` and `feed` are mutually exclusive and an empty `src` is rejected
(`_validate_openwrt_package_args`, `:32-75`). `override=True` requires a local
package.

`expected_source()` (`:169-175`) is the single source of truth for where a local
package must appear; `validate_packages` compares the index entry against it.

## Resolution Rules

`validate_packages` (`lib/openwrt/target.py:719-798`):

1. Load `tmp/.packageinfo`; a missing file is `fatal` with the hint that
   `prepare-tmpinfo` did not run.
2. Reject any duplicate package name anywhere in the index.
3. Local packages: exactly one entry, and its `Source-Makefile` must equal
   `expected_source()`.
4. Feed packages: `index.select(name, feed=...)` must return an entry whose
   `feed` matches; a name found in a different feed is a dedicated message
   ("resolved to X, not to feed Y").
5. Bare names: resolved anywhere; a virtual name logs which provider was
   selected.

`OpenWrtPackage.resolve()` (`:187-232`) is the same logic as a pure function used
by `FeedPackages`/reporting; keep both in sync when adding a status.

`FeedPackages(feed, [names])` (`:241-268`) expands to one `OpenWrtPackage` per
name; a feed name is validated once, not per package.

## Installing

`OpenWrt._install_groups` (`lib/openwrt/target.py:262-267`) groups packages by
`(feed, override)`, so one `scripts/feeds install -p <feed> a b c` covers a whole
group. `_install_steps` (`:531-560`) first calls `check_install` for every group
and aborts with all problems at once, then installs.

Overrides install from the generated `openwrt_local` `src-link` feed with
`-f`; core directories are never deleted (`_install_overrides_steps`, `:562-573`).
`_target_check_step` (`:703-716`) refuses a local package that would overwrite a
tracked core Makefile unless `override=True` was declared.

## CONFIG Symbols

`OpenWrtPackage.config_name(index)` (`:177-185`) maps the declared name to the
symbol written into `.config`. A virtual name resolves to its concrete provider
and logs a warning; local packages keep their own name.

## Anti-Patterns

- Accepting "first match wins" for a duplicated name.
- Installing feed packages without the per-group pre-check; a partial install
  leaves the tree in a state that is hard to reason about.
- Writing `CONFIG_PACKAGE_<virtual>` because resolution was skipped.

## Verification

```bash
python3 -m unittest tests.test_openwrt_package tests.test_openwrt -q
```