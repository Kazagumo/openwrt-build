# Recipes Spec

A recipe is a Python module that declares `Package`/`OpenWrt`/`HonkBuilder`
objects and ends with `callBuildTarget(...)`. Recipes are the entry points CI
runs; the framework under them is generic.

## Pre-Development Checklist

- [ ] The recipe imports from `lib.*` and declares, never implements, build
      logic.
- [ ] `if __name__ == "__main__": raise SystemExit(callBuildTarget(...))` is the
      last statement, so importing the module does not build anything.
- [ ] Pinned inputs (revisions, SDK, checksums) are named constants at module
      level.
- [ ] The recipe runs under `--dry-run` without touching the network or disk.

## Quality Check

- [ ] `python3 <recipe>.py --dry-run` renders a plan.
- [ ] `python3 -m py_compile <recipe>.py` and the recipe import succeeds from the
      repository root.
- [ ] Any new step is reachable from a declared target, not dead code.

## Guidelines

| Guide | Content |
|-------|---------|
| [Entry Scripts](./entry-scripts.md) | file shape, imports, constants, CLI, examples |
| [honk Build](./honk.md) | `HonkBuilder`, OpenWrt SDK toolchain, eBPF, CI workflow |

## Reference Recipes

- `examples/x86_64_generic.py` — the development target; pinned OpenWrt
  revision, config seed via `fetchUrl`, local feed and local package.
- `airpi_ap3000m.py` — the firmware recipe; forked OpenWrt tree with
  `support-files/` overlays, branched feeds, a `daeuniverse` feed whose `src`
  clones honk into `honk/src`, and extra kernel config.
- `build-honk.py` — the standalone honk-core build used by CI.