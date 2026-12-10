# Entry Scripts

## Shape

```python
"""One-line purpose."""

from lib.executor import callBuildTarget
from lib.openwrt import Feed, OpenWrt, OpenWrtPackage
from lib.package import PackageSourceCode

OPENWRT_REV = "<40-hex>"

firmware = OpenWrt(
    src=PackageSourceCode().fetchFromGithub(
        owner="openwrt", repo="openwrt", rev=OPENWRT_REV,
    ),
    target="x86",
    subtarget="64",
    profile="Generic",
    ...
)


if __name__ == "__main__":
    raise SystemExit(callBuildTarget(firmware))
```

`examples/x86_64_generic.py` is the canonical example.

Rules:

- The module-level `firmware`/`honk` object exists so tests and `--dry-run`
  can import it without executing a build.
- Do not call `callBuildTarget` at import time. Both reference recipes now end
  with `if __name__ == "__main__": raise SystemExit(callBuildTarget(...))`
  (`airpi_ap3000m.py:209`, `examples/x86_64_generic.py:60-61`), so importing a
  recipe never starts a build.
- `examples/x86_64_generic.py:6` inserts the repository root on `sys.path` so
  the script runs from anywhere; recipes at the repository root do not need it
  but must be run from the root for relative paths to resolve.

## Pins

Any external input that changes over time is a named constant:

- source revision — `examples/x86_64_generic.py:12`
- config seed URL + sha256 — `examples/x86_64_generic.py:29-33`
- SDK version/archive/checksum — `honk/honk.py:70-85`

Never inline a bare SHA or URL in the call that uses it; CI and reviewers grep
for these constants.

## Declaring Inputs

| Need | Declaration |
|------|-------------|
| fetch a repository at a revision | `PackageSourceCode().fetchFromGithub(owner, repo, rev=)` |
| one config file | `fetchUrl(url, sha256=)` as `config=` |
| patch a checkout | `.applyPatches("path/to/patches")` |
| feed not referenced by a package | still list it in `feeds=(...)`; update covers all |
| local package | `OpenWrtPackage(name, path="...")` |
| override a core package | `OpenWrtPackage(name, path=..., override=True)` |
| extra kernel/config symbols | `extraConfig=` (appended verbatim, then validated) |

`airpi_ap3000m.py:23-36` keeps long kernel config in a module-level string and
passes it as `extraConfig=`; that is the expected style for multi-line verbatim
config. `:38-204` is then a single `OpenWrt(...)` declaration, including feeds
that carry their own source (`:84-95`) and the toolchain hook
`buildEnv=honk_rust_env` (`:62`).

A recipe is descriptive: no classes, no helper functions. Anything that needs
logic lives in a module (`honk/rustenv.py`, `lib/...`) and the recipe only
builds the object and passes it in.

## CLI

The framework supplies `--dry-run`, `-t/--target`, `--build-dir`, `--retries`
and `-v`. Recipes should not add arguments of their own; expose variation
through constants or a separate module.

CI relies on that surface:

- `.github/workflows/honk-core.yml` runs `python3 build-honk.py`, and retries
  once with `--verbose` when the first attempt fails.
- `.github/workflows/airpi-ap3000m.yml` runs `python3 airpi_ap3000m.py`.

## Anti-Patterns

- A recipe that reads environment variables to change behaviour; put the value
  in the declaration so `--dry-run` reflects it.
- Building paths from `os.getcwd()`; use `os.path.dirname(os.path.abspath(__file__))`
  when a recipe must reference files next to itself
  (`examples/x86_64_generic.py:13`).
- Importing a recipe module from another recipe.

## Verification

```bash
python3 examples/x86_64_generic.py --dry-run
python3 airpi_ap3000m.py --dry-run
python3 -m unittest tests.test_examples -q
```