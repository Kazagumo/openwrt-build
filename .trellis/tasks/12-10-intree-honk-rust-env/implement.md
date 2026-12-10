# Design: recipe-provided honk Rust environment

## Boundary

```text
airpi_ap3000m.py
  └── OpenWrt(buildEnv=HonkRustEnv(...))        ← new optional hook
        ├── step "准备构建工具链"                ← runs before make
        └── make download / make                ← gets env from buildEnv.env(ctx)

honk/rustenv.py                                 ← new module
  ├── prepare(ctx): rustup + toolchains + bpf-linker into .build/tools/honk-rust
  └── env(ctx): PATH / RUSTUP_HOME / CARGO_HOME for every make subprocess
```

Why a hook on `OpenWrt` instead of a global: the recipe already owns the
`make` invocation (`lib/openwrt/target.py:616-631`), and only this recipe needs
a Rust toolchain. A global install would change behaviour for every recipe.

## New module: `honk/rustenv.py`

### `HonkRustEnv`

```python
HonkRustEnv(
    source: Callable[[BuildCtx], str],   # <openwrt>/feeds/<feed>/honk/src
    rust_target: str = "aarch64-unknown-linux-musl",
    toolchain_root: str = "tools/honk-rust",   # under ctx.getWorkspace()
)
```

Constants (module level, all pinned):

| Constant | Source |
|----------|--------|
| `RUSTUP_VERSION`, per-host sha256 | static.rust-lang.org/rustup/archive/<ver>/ |
| `BPF_LINKER_VERSION`, `BPF_LINKER_SHA256` | mirror of `openwrt-honk/ci/pins.env:13-14` (`0.11.0`) |
| host triples | same rules as `honk/honk.py:396` (`x86_64`/`aarch64` × Linux/Darwin) |

Channels are **not** pinned here: they are read from the honk checkout
(`rust-toolchain.toml` and `crates/honk-ebpf/rust-toolchain.toml`), which is the
single source of truth `build.sh` already relies on.

### `prepare(ctx) -> BuildResult`

1. Resolve `source`; missing → fatal naming the feed checkout and the fact that
   `feeds update` must have run.
2. Read both channels with the existing regex helper (extract `_read_channel`
   from `honk/honk.py:221` into a shared helper, or duplicate a 6-line reader —
   prefer moving it to `lib/tools/rustenv.py`-like shared location; see
   "Reuse" below).
3. Ensure layout under `<workspace>/tools/honk-rust`:
   `bin/`, `rustup/`, `cargo/`.
4. Install `rustup-init` once (download → sha256 → chmod → run `-y --no-modify-path
   --default-toolchain none`); idempotent by binary existence.
5. `rustup toolchain install <stable> --profile minimal` (skip if the toolchain
   directory exists).
6. `rustup toolchain install <nightly> --profile minimal --component rust-src
   --component llvm-tools` (skip if present).
7. `rustup target add --toolchain <stable> <rust_target>` (skip if
   `rustlib/<rust_target>` exists).
8. Install `bpf-linker` into `bin/` (download `.tar.zst` → sha256 → `zstd -d` →
   `tar -x`), skip when the binary exists and `--version` matches.
9. Verify: `cargo --version`, `rustc --version`, `bpf-linker --version`.

Every step returns `BuildResult`; downloads are `recoverable`, pin mismatches are
`fatal`. Network failures thus retry through the executor.

### `env(ctx) -> dict[str, str]`

Returns a **complete** environment (`os.environ` copy):

- `PATH` = `<root>/bin` + current `PATH`
- `RUSTUP_HOME` = `<root>/rustup`
- `CARGO_HOME` = `<root>/cargo`
- remove `RUSTFLAGS`, `CARGO_ENCODED_RUSTFLAGS`, `RUSTUP_TOOLCHAIN`
- keep `CARGO_BUILD_JOBS` untouched (make's `-j` governs)

Returning a full copy matters: `lib/tools/make.py:57-64` passes `env` straight to
`subprocess.run`, and a partial env would erase `HOME`, locale and proxy
settings the OpenWrt build needs.

## Changes to `lib/openwrt/target.py`

1. Constructor parameter `buildEnv: Optional[object] = None`; validated as
   "has callable `prepare` and `env`" else `TypeError`.
2. New condition `has_build_env()`.
3. `编译` target gains, before `下载源码包`:
   `ConditionalSteps(when=self.has_build_env, steps=["准备构建工具链"])`.
   `下载源码包` does not need Rust, so the ordering only matters for `编译固件`;
   putting it before download keeps one place for "environment ready".
4. `@build_step("准备构建工具链")` factory → `[Step("prepare honk rust env",
   lambda ctx: self.buildEnv.prepare(ctx))]`.
5. `_run_make_step` passes `env=self.buildEnv.env(ctx)` when set; `None`
   otherwise (current behaviour preserved for every other recipe).

No change to `write_conf`/feeds flow: the honk sources are already checked out by
`Feed(src=...)` before 编译 runs.

## Compatibility

- Recipes without `buildEnv` behave exactly as today.
- `daeuniverse/openwrt-packages` stays untouched: `build.sh` discovers `cargo`,
  `rustup`, `bpf-linker` on `PATH` and does its own cc/cxx wrapping.
- Zig is intentionally **not** installed: `build.sh` compiles with OpenWrt's own
  gcc/g++ and only strips `--target` flags. Adding Zig would be dead weight
  (~50 MB download) with no consumer.
- `honk/honk.py` keeps its SDK/Zig/static path for standalone `honk-core`
  artifacts; it is not used by the firmware build.

## Risks

| Risk | Mitigation |
|------|------------|
| rustup archive URL/checksum drift | pin version + sha256; failure is a readable `fatal` |
| first build downloads several hundred MB | skip checks make reruns offline; document the cache location |
| crates.io availability during `make` | nothing new: `build.sh` always needed it; retry comes from the executor only for the prepare step, cargo failures surface as make failures |
| `ARCH_PACKAGES` may differ from `aarch64` | `rust_target` is a constructor argument; the Airpi recipe passes `aarch64-unknown-linux-musl` explicitly |
| `bpf-linker` host binary mismatch | host triple is derived the same way as `honk/honk.py:396`; unsupported hosts fail at prepare time |

## Reuse

- `download_file` (`lib/tools/download.py:103`) for every download + sha256.
- `run_tools.run` / `error_detail` for every command.
- `_host_bpf_linker_asset` logic and `_read_channel` from `honk/honk.py`:
  move them to module-level helpers imported by both, so `honk.py` and
  `rustenv.py` cannot drift.

## Rollback

Delete `buildEnv=` from the recipe and the `准备构建工具链` step: the firmware
build returns to requiring an externally prepared toolchain, exactly as today.
`honk/rustenv.py` can stay unused.</think>

<｜DSML｜ calls>
<｜DSML｜ invoke name="write">
<｜DSML｜ parameter name="content" string="true"># Implementation Plan

## Order

1. **Shared helpers** (`honk/honk.py` → module level)
   - Lift `_read_channel` (currently `HonkBuilder._read_channel`) and
     `_host_bpf_linker_asset` (`:396`) to module functions, keep the class
     methods as thin wrappers so `honk.py` behaviour is unchanged.
   - Verify `tests/test_honk.py` still passes.

2. **`honk/rustenv.py`**
   - `HONK_RUST_TARGET = "aarch64-unknown-linux-musl"`
   - pinned `RUSTUP_VERSION`/`RUSTUP_SHA256` (per host triple) and
     `BPF_LINKER_VERSION`/`BPF_LINKER_SHA256` (0.11.0).
   - `HonkRustEnv.prepare(ctx)` and `.env(ctx)` per `design.md`.
   - Every failure path returns `BuildResult`; no bare exceptions.

3. **`lib/openwrt/target.py`**
   - `buildEnv` parameter + validation (`prepare`/`env` callables).
   - `has_build_env()` condition, `准备构建工具链` step factory, target wiring.
   - `_run_make_step` env injection.

4. **`airpi_ap3000m.py`**
   - Build the env object next to `firmware`:
     `HonkRustEnv(source=lambda ctx: os.path.join(ctx.getBuildDir(), "op",
     "feeds", "daeuniverse", "honk", "src"))`
   - Pass `buildEnv=` to `OpenWrt(...)`.

5. **Docs**
   - `README.md`: how the toolchain is provisioned, cache location, and that
     `make` is invoked with the injected env.
   - `.trellis/spec/openwrt-build/recipes/` gets a short section; `openwrt/`
     spec notes the `buildEnv` hook.

6. **Tests**
   - `tests/test_rustenv.py`: layout/idempotency with mocked `run` and
     `download_file`; `env()` contains the three variables and drops
     `RUSTFLAGS`; unsupported host fails.
   - `tests/test_openwrt.py`: `buildEnv` validation, condition, step order
     (`准备构建工具链` before `下载源码包`), and that `env` reaches `run_make`
     (patch `make_tools.run_make` and assert the `env` kwarg).

## Validation

```bash
python3 -m py_compile honk/rustenv.py lib/openwrt/target.py airpi_ap3000m.py
python3 -m unittest tests.test_rustenv tests.test_openwrt tests.test_honk -q
python3 -m unittest discover -s tests -q
python3 airpi_ap3000m.py --dry-run    # must show 准备构建工具链 in 编译
```

Real build check (Linux only, not runnable on this macOS host):

```bash
make package/feeds/daeuniverse/honk/compile   # after our env injection
readelf -d .../honk-core | grep NEEDED        # libc, libgcc_s, libstdc++ only
```

In CI: run `.github/workflows/airpi-ap3000m.yml` once; the honk package should
compile during `make`, with `准备构建工具链` logged before it.

## Risky files / rollback points

- `lib/openwrt/target.py` — touches the shared target list and `make`
  invocation; any regression affects every recipe. Keep the `buildEnv is None`
  path byte-identical to today.
- `honk/honk.py` — moving helpers must not change `HonkBuilder` behaviour;
  `tests/test_honk.py` is the guard.
- Rollback = revert the `buildEnv=` wiring; the firmware build then needs the
  toolchain prepared externally again.

## Pre-`task.py start` checks

- [ ] `prd.md` has no blocking questions left (D chosen; Zig excluded by
      evidence).
- [ ] `design.md` reflects the daeuniverse `build.sh` contract (PATH tools,
      no Zig, dynamic linking).
- [ ] No product-code edits before approval.