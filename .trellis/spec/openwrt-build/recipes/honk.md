# honk Build

`honk/honk.py` (`HonkBuilder`) builds `honk-core` for OpenWrt with an OpenWrt
SDK toolchain and drops the binary into the prepared `openwrt-honk` tree.
`build-honk.py` is the CI entry point for the same recipe.

## Why This Recipe Is Separate

Upstream `daeuniverse/honk` builds in an Alpine container. OpenWrt cannot use
that binary, so this recipe cross-compiles with the **firmware's own SDK**
(gcc 14.3.0 + musl 1.2.5), which keeps `boring-sys`, jemalloc and `rusqlite`
linked against the same libc the device runs. No container runtime and no Zig.

## Pinned Inputs

All at `honk/honk.py:70-85`; bumping the SDK means bumping all of them together:

| Constant | Value |
|----------|-------|
| `SDK_VERSION` | `25.12.4` |
| `SDK_TARGET` | `mediatek/filogic` |
| `SDK_ARCHIVE` | the published `.tar.zst` name |
| `SDK_URL` | `downloads.openwrt.org/.../targets/<target>/<archive>` |
| `SDK_SHA256` | checksum from the release `sha256sums` |

`ARCH_TARGETS` only declares `aarch64`; each extra architecture needs its own
SDK download, so add one deliberately.

## Targets and Steps

`BuildTarget` groups (`:175-210`): 准备源码 → 安装工具链 → 编译 →
更新openwrt-honk. Step names are Chinese, matching the rest of the framework.

安装工具链 order matters:

1. 检查构建环境 — `REQUIRED_TOOLS` plus host tool checks.
2. 安装SDK工具链 — `_install_sdk` (`:521`): download, verify sha256, `zstd -d`,
   `tar -xf`, atomic move to `.build/tools/sdk-<version>`, drop the archives.
   Re-running is cheap because an extracted tree short-circuits.
3. 安装Rust工具链 — reads both `rust-toolchain.toml` files (`stable` and the
   eBPF nightly) and adds the musl target.
4. 安装bpf-linker — version/sha256 from the upstream `.github/ci/pins.env`.

## Cross-Build Environment

`_sdk_env` (`:698`) is the single place that wires the toolchain:

- `CC_/CXX_/AR_/RANLIB_aarch64_unknown_linux_musl` → SDK binaries
- `CARGO_TARGET_AARCH64_UNKNOWN_LINUX_MUSL_LINKER` → SDK gcc
- `CARGO_TARGET_..._RUSTFLAGS` → `-C target-feature=+crt-static -C link-self-contained=no`
- `BINDGEN_EXTRA_CLANG_ARGS` → `-isystem` entries inside the SDK
- `STAGING_DIR` / `STAGING_DIR_HOST` → required, see below
- `CMAKE_TOOLCHAIN_FILE` → generated file, see below

Three hard-won details:

1. **`STAGING_DIR` must be set.** The SDK's gcc `specs` file injects
   `-idirafter %:getenv(STAGING_DIR /usr/include)` and
   `-L %:getenv(STAGING_DIR /usr/lib)`; with the variable unset gcc only warns
   and expands to nothing, corrupting the next argument. OpenWrt's own
   `rules.mk:183` exports it for exactly this reason.
2. **CMake must be told it is cross compiling.** `_write_cmake_toolchain`
   (`:650`) writes `CMAKE_SYSTEM_NAME Linux` + compilers + pre-set
   `HAVE_STD_REGEX`/`HAVE_STEADY_CLOCK`. Without it BoringSSL's bundled Google
   Benchmark tries to *run* an aarch64 probe binary on the host and configure
   fails ("Failed to determine the source files for the regular expression
   backend").
3. **`libunwind.a` does not exist in the SDK.** Rust's std links
   `#[link(name = "unwind", kind = "static")]` on musl;
   `_ensure_unwind_library` (`:1008`) publishes `libgcc_eh.a` under that name in
   the toolchain's gcc lib directory, because `-C link-self-contained=no`
   removed rustc's own copy from the search path.

## eBPF

`_build_ebpf` (`:927`) builds with the pinned nightly and `-Zbuild-std=core`.
`_check_btf` (`:949`) asserts the object has a `.BTF` section **and** writes
`honk-ebpf.toolchain` next to it. The stamp is mandatory: `honk-core/build.rs`
only reuses an object whose stamp matches `crates/honk-ebpf/rust-toolchain.toml`
exactly (no newline), otherwise it shells out to `cargo +<nightly>` mid-build.

## Features

`HONK_FEATURES = "clash-api,ebpf,rprx,native-api,jemalloc"` (the library
default) is passed with `--no-default-features`, so the set is exact.
`build-honk.py` overrides it with
`clash-api,ebpf,rprx,native-ui,jemalloc` for the CI artifact, i.e. the doona
dashboard is embedded there.

`native-ui` needs `HONK_DOONA_DIR`: `honk-core/build.rs` reads it and the
`<dir>-lite` sibling at build time. The `安装Doona UI` step
(`HonkBuilder._install_doona`) handles it:

- pins come from the honk checkout's `.github/ci/pins.env`
  (`DOONA_VERSION`, `DOONA_SHA256`, `DOONA_LITE_SHA256`) — the same values
  upstream's `ci/fetch-doona.sh` uses;
- both `doona-<version>.tar.gz` and `doona-lite-<version>.tar.gz` are
  downloaded with sha256 verification and extracted with
  `lib/tools/archive.extract_archive`, then unpacked as
  `.build/tools/doona` and `.build/tools/doona-lite`;
- `fonts/` is dropped (shipped separately, never embedded) and `index.html`
  must exist in both editions;
- `.build/tools/.doona-version` records the version, so reruns skip the
  download;
- `_install_doona` records `HONK_DOONA_DIR` in the builder's `_env` dictionary
  (both on the fresh and the cached path), and `_build_core` simply merges
  `self._env` into the cargo environment. Preparation steps therefore
  contribute variables without `_build_core` knowing which feature needed
  them; running `编译honk-core` without the toolchain target surfaces honk's
  own `build.rs` diagnostic instead.

## Failure Reporting

`_run_command(..., max_output=..., log_path=...)` (`:265-318`) writes the full
output of the failing command to `.build/logs/<name>.log` and appends the path to
the error. Keep that for any long-running build step; the default 800-character
tail truncation is not enough for C/C++ compile errors.

## Kernel BTF

honk-core resolves CO-RE relocations at startup from
`/sys/kernel/btf/vmlinux`, falling back to `/usr/lib/debug/boot/vmlinux`
(`crates/honk-core/src/ebpf/real/btf.rs:9-11`).  A kernel built without BTF has
neither file and honk refuses to start.

The recipe must therefore set, in `extraConfig`:

```text
CONFIG_KERNEL_DEBUG_INFO=y
CONFIG_KERNEL_DEBUG_INFO_REDUCED=n
CONFIG_KERNEL_DEBUG_INFO_BTF=y
```

`KERNEL_DEBUG_INFO_BTF` depends on the first two, selects `DWARVES` (the host
`pahole` tool built by `tools/dwarves`) and only defaults to `y` for a
`BUILDBOT` build, so it has to be explicit.  OpenWrt's generic
`config-6.12` ships `# CONFIG_DEBUG_INFO_BTF is not set`.

`vmlinux-btf-builtin` (installed by the Airpi recipe) is an **empty** package
that only satisfies the `@vmlinux-btf` dependency for kernels carrying their
own BTF; it installs no blob.  The real `vmlinux-btf` package ships a detached
blob built by daeuniverse's workflow and is pinned to one exact kernel, so it
does not fit a self-built kernel.

## In-Tree Build (daeuniverse feed)

The Airpi recipe installs `luci-app-honk` from the `daeuniverse` feed, whose
`honk` package **compiles honk-core inside the OpenWrt tree** via
`honk/build.sh`.  That script:

- needs `cargo`, `rustc`, `rustup`, `bpf-linker` on `PATH`, with the toolchains
  pinned by the honk checkout's own `rust-toolchain.toml` files;
- compiles with OpenWrt's `TARGET_CROSS` gcc/g++, wrapping them only to drop
  CMake's `--target` flags — **Zig is not involved**;
- links dynamically (`-C link-self-contained=no -C target-feature=-crt-static`)
  against OpenWrt musl, and rejects `libsystemd` dependencies;
- fetches the doona archive at build time for `native-ui`.

`honk/rustenv.py` provides that environment without touching the OpenWrt tree;
the recipe only declares it (`airpi_ap3000m.py:16-21`):

```python
HonkRustEnv(source=lambda ctx: os.path.join(
    ctx.getBuildDir(), "op", "feeds", "daeuniverse", "honk", "src"))
```

`OpenWrt(buildEnv=...)` adds the `准备构建工具链` step (before `下载源码包`) and
passes `buildEnv.env(ctx)` into every `make` (`lib/openwrt/target.py:636-653`).
Everything lands in `.build/tools/honk-rust`, and reruns skip existing
toolchains, targets and bpf-linker.

An existing rustup built for another host is replaced: `prepare` compares
`rustup show`'s `Default host` with `host_rustup_triple()` and, on a mismatch,
drops `cargo/bin` and the rustup home (the `cargo/registry` cache survives)
before installing the correct build. Without that, a machine that once got the
musl build keeps installing musl-host toolchains and `rustc` dies with
`_Unwind_*` relocation errors. Verification calls `rustc
+<channel>-<host> --version` so the check cannot fall back to the wrong host.

Pins that live in `honk/rustenv.py`: rustup `1.28.2` (+ per-host sha256,
gnu build on glibc hosts and musl build on musl hosts), `bpf-linker` `0.11.0`
(always the static musl asset).  `host_rustup_triple()` reads
`platform.libc_ver()`, because rustup installs toolchains for the triple it was
built for: the musl build on a glibc box would install
`x86_64-unknown-linux-musl` host toolchains there.  Pins that come from the honk checkout: both toolchain
channels and the doona version.

## CI

`.github/workflows/honk-core.yml`:

- manual dispatch only, `HONK_ARCH` fixed to `aarch64`
- builds, then collects `honk-core` and asserts it has no `PT_INTERP` and no
  `DT_NEEDED` (OpenWrt is musl, static only)
- uploads `honk-core-aarch64`; **never** creates a release
- on failure: uploads `.build/logs/`, retries once with `--verbose`, uploads the
  second log set, and only fails the job when both attempts fail

## Verification

```bash
python3 build-honk.py --dry-run
python3 -m unittest tests.test_honk -q
```