# Cross-Layer Thinking

This repository is one Python project with five layers. Bugs here almost always
sit on a boundary, so check the boundary contract before adding code.

## Layer Map

```text
recipes (entry scripts, honk/)
        │  declares inputs, never implements work
        ▼
openwrt/  (Feeds, OpenWrt, OpenWrtPackage, config)
        │  domain decisions, BuildResult messages
        ▼
core/     (BuildResult, Step, BuildTarget, PackageSourceCode, executor)
        │  scheduling, retries, dry-run, scopes
        ▼
tooling/  (run, git, make, download, archive, copy, patch)
        │  the only contact with processes and the filesystem
        ▼
OS / network / OpenWrt checkout
```

## Contracts Per Boundary

| Boundary | Contract | Failure mode if broken |
|----------|----------|------------------------|
| tooling → core | return `BuildResult`; `127` = missing tool, `124` = timeout | callers branch on exceptions, lose retry semantics |
| core → openwrt | a step returns a result; raising is a programming bug | traceback noise instead of one diagnostic line |
| openwrt → recipes | declarations only; predicates are methods on `OpenWrt` | recipe logic becomes untestable and invisible to `--dry-run` |
| executor → any step | scope directory already exists before `run` | "missing dir" checks pass on an empty directory that was just created |
| any → filesystem | writes are relative to the scope, atomic, repeatable | half-written trees and non-idempotent reruns |

## Questions To Ask Before Editing

- Does this belong to a domain rule (openwrt/), a scheduling concern (core/) or
  a process/FS concern (tooling/)?
- Is the same fact already derived somewhere else? Feed membership comes **only**
  from `Source-Makefile`; package names come **only** from
  `tmp/.packageinfo` / `feeds/<feed>.index`; tar/zip paths come **only** from
  `_member_parts`.
- Will this run twice? Then it must be idempotent, or it must reset what it
  owns first (see `openwrt/feeds.md`, `reset_modified_feeds`).
- Does `--dry-run` reach this code? Then it must not touch disk or network.

## Reuse Before Adding

Search first — these already exist:

| Need | Existing helper |
|------|-----------------|
| validate an argument | `ArgumentValidator.validate` (`lib/arguments.py`) |
| run a command | `lib/tools/run.run` + `error_detail` |
| fetch a repo at a ref | `fetch_repo` (`lib/tools/git.py`) |
| download with checksum | `download_file` (`lib/tools/download.py`) |
| extract an archive safely | `extract_archive` (`lib/tools/archive.py`) |
| overlay-copy a tree | `copy_tree_overlay` (`lib/tools/copy.py`) |
| apply patches idempotently | `applyPatches` (`lib/package.py`) |
| locate the OpenWrt tree | `OpenWrt._root` (`lib/openwrt/target.py`) |
| group feed installs | `OpenWrt._install_groups` |

Anti-pattern: a second implementation "because the existing one is in another
package". Moving the helper is the fix, not copying it.

## Verifying Review Findings

Before acting on a review claim, confirm it against the code:

- "Missing validation" — is the input actually untrusted? Declarations come from
  the recipe, which is reviewed code.
- "This can race" — is the step scoped and sequential? The executor is strictly
  sequential per target.
- "Behaviour changed" — check the comment and the test that pins it; several
  choices here are deliberate (see the anchors in `core/`).

## When A Bug Slips Through

Add the missing rule to the layer that owns it, with a file anchor and a test
name. Do not add it to this page; this page only routes you to the layer docs.