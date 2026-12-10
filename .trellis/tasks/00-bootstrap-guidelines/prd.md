# Bootstrap Guidelines: openwrt-build

**Status**: spec set written and verified; awaiting developer review/commit.

## What this project is

A single Python project (≈10.9k lines, `unittest` only) that prepares an OpenWrt
source tree, feeds and packages from declarative recipes, then builds firmware
or a single package (honk-core).

- Package: `openwrt-build`, `path: .` — `openwrt/` and `support-files/` are
  build outputs (cloned tree / cloned feed), not packages.
- Trellis auto-detection had registered those two directories as packages and
  generated frontend/backend templates; both template trees were removed and
  `config.yaml` now declares one package.

## Spec set produced

```text
.trellis/spec/guides/index.md                      cross-layer contract + reuse table
.trellis/spec/openwrt-build/core/                  build model, executor, package source
.trellis/spec/openwrt-build/openwrt/               feeds, packages, config/target
.trellis/spec/openwrt-build/tooling/               process contract, filesystem safety
.trellis/spec/openwrt-build/recipes/               entry scripts, honk build
.trellis/spec/openwrt-build/testing/               unit-test conventions
```

Every layer has an `index.md` with a pre-development checklist, a quality check
and the file anchors; topic files carry the rules with `file:line` evidence.

## Evidence used

Read end to end before writing: `lib/build.py`, `lib/executor.py`,
`lib/arguments.py`, `lib/package.py`, `lib/openwrt/{feeds,target,config,package}.py`,
`lib/tools/*`, `honk/honk.py`, `airpi_ap3000m.py`, `build-honk.py`,
`examples/x86_64_generic.py`, `tests/helpers.py` and the test suite layout.

## Anti-patterns captured (from real failures in this repo)

- Executor creates a step's scope directory **before** running it, so a step
  cannot detect a missing directory — feed sources need an unscoped check step.
- SDK gcc `specs` inject `%:getenv(STAGING_DIR …)`; leaving it unset corrupts the
  compile command instead of failing loudly.
- CMake must be told `CMAKE_SYSTEM_NAME` for BoringSSL's bundled Google
  Benchmark, otherwise it tries to run an aarch64 probe on the host.
- Rust's musl std links `-lunwind`, absent from the SDK; `libgcc_eh.a` is
  published under that name.
- Default 800-character error output hid a C++ compile error; long builds pass
  `max_output` and write a full log.

## Verification done

- `python3 .trellis/scripts/get_context.py --mode packages` lists the five layers.
- All relative links in `.trellis/spec/` resolve; no `To fill`/TODO/placeholder
  text remains (checked with grep).
- `python3 -m unittest discover -s tests -q`: only the pre-existing
  `test_examples.test_airpi_example` error (missing `examples/airpi_ap3000m.py`).

## Follow-ups (optional)

- Move `airpi_ap3000m.py` under `examples/` (or add the expected example file) so
  `test_examples` passes.
- Add a `docs/` layer spec only if documentation starts carrying decisions.