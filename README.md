# openwrt-build

Declarative Python framework that prepares an OpenWrt source tree, custom
feeds, packages and a configuration, then downloads sources and compiles the
firmware. It covers source/feed preparation, archive extraction, package
validation, `.config` generation, `make defconfig`, config validation/diff,
`make download -j`, `make -j`, and optional artifact linking.

## Requirements

- Ubuntu 24.04 x86_64 build machine (the framework also runs on macOS for
  development and unit tests).
- Python >= 3.10.
- `git`, GNU make >= 4 (`gmake` on macOS), `perl`, and one of `aria2c`,
  `wget` or `curl`.
- Network access to GitHub / OpenWrt feed servers.

## Quick start

```bash
# Print the plan without creating anything
python3 examples/x86_64_generic.py --dry-run

# Run the default target (the last declared one: 编译)
python3 examples/x86_64_generic.py

# Only prepare the OpenWrt source tree
python3 examples/x86_64_generic.py --target 准备源码
```

Run the commands from the repository root: relative `path=` values in recipes
are resolved against the current directory.

## Build targets

A buildable declares `buildtarget: list[BuildTarget]`. Each target combines
named steps (declared with `@build_step("名称")`) and previously declared
targets:

```python
BuildTarget(
    "编译",
    ["准备源码", "更新/安装Feeds", "配置", "下载源码包", "编译固件"],
),
```

OpenWrt currently declares:

| Target | Contents |
| --- | --- |
| `准备源码` | 获取源码、校验目标、config 源、override 包暂存 |
| `更新/安装Feeds` | feeds 写入/更新/源码修改/安装、本地包、包索引与校验 |
| `配置` | seed 重命名、配置生成、`make defconfig`、校验、diff |
| `编译` | `准备源码` + `更新/安装Feeds` + `配置` + 可选 `准备构建工具链` + `make download -j` + `make -j` + 可选 `bin` 输出链接 |

- The default target is the last declared one (`编译`).
- `--target/-t` selects a target explicitly.
- Conditions are part of the target declaration, not hidden in step code:

```python
ConditionalSteps(
    when=self.needs_feeds,
    steps=["写入Feeds配置", "更新Feeds"],
)
```

  The condition is evaluated once when the target is expanded; false skips the
  whole group. `getSteps(["准备源码"])` expands a target, while directly naming
  a single step bypasses target-level conditions.
- `--target 准备源码` only touches the source tree; `--target 编译` runs the
  complete source → feeds → config → download → compile chain.
- `--dry-run` resolves the plan through `getBuildPlan()` and prints the target
  hierarchy, not a flat step list:

```text
dry-run: target 编译 (4 targets, 20 steps)
build dir: .build/src
target 编译
├─ target 准备源码
│  ├─ 获取源码
│  │  └─ would git fetch ...
│  └─ 校验目标
│     └─ would verify target x86/64
├─ target 更新/安装Feeds
│  ├─ 写入Feeds配置
│  │  └─ would write feeds.conf
│  ...
├─ target 配置
│  ├─ 生成配置
│  ...
├─ 下载源码包
│  └─ would make download -j <N>
└─ 编译固件
   └─ would make -j <N>
```

  Tree connectors show target/step nesting, `build_dir` is printed once, and
  `cwd:` only appears when a step changes directory. Colors are used only on a
  TTY (and honor `NO_COLOR`). If a step cannot be expanded, dry-run prints a
  red `error:` entry and continues with the remaining steps instead of
  aborting.

## Build output

After `make -j` succeeds, the `bin` directory of the OpenWrt build tree can be
linked into a stable output directory:

```python
firmware = OpenWrt(
    ...,
    output="./dist",
)
```

or on a package declaration:

```python
OpenWrtPackage("luci-app-honk", feed="honk", output="./dist")
```

`output` is the parent directory; the link is created as `<output>/bin`:

```text
./dist/bin -> .build/src/openwrt/bin
```

`OpenWrt(output=...)` takes precedence; conflicting package outputs are
rejected. An existing directory at `<output>/bin` is not replaced; remove it
manually or choose another path.

Everything is written under `.build/`:

```text
.build/
├── config/                    # config seed staging (removed after rename)
├── config.diff                # generated diffconfig output
├── local-feeds/<name>/        # sources of override local packages (src-link feed)
└── src/openwrt/               # OpenWrt source tree
    ├── .config                # generated complete config
    ├── feeds.conf             # generated from the recipe
    ├── feeds/<feed>/          # all declared feeds are updated
    ├── package/<name>/        # normal local packages
    ├── package/feeds/<feed>/  # installed feed packages
    └── tmp/.packageinfo       # authoritative package index
```

## Package kinds

| Kind | Declaration | Placement |
| --- | --- | --- |
| Generic source package | `Package(name, src=PackageSourceCode()...)` | `.build/src/<dest>` |
| OpenWrt normal local package | `OpenWrtPackage("hello", path="examples/packages/hello")` | `<openwrt>/package/hello` |
| OpenWrt override local package | `OpenWrtPackage("hello", path=..., override=True)` | `src-link` local feed, installed as `package/feeds/openwrt_local/hello` |
| Core package | `OpenWrtPackage("dropbear")` | validated in `tmp/.packageinfo` |
| Feed package | `OpenWrtPackage("luci", feed="luci")` | installed from that feed, validated in `tmp/.packageinfo` |

Several packages from one feed can be declared in one call:

```python
OpenWrtPackage.from_feed("luci", ["luci", "luci-ssl"])
```

They are installed with a single `./scripts/feeds install -p luci luci luci-ssl`.

A feed package name may also be a virtual package provided through
`Provides:` (for example `wget` is provided by `wget-ssl` and
`wget-nossl`).  The installer accepts the virtual name; for `CONFIG_PACKAGE_*`
the framework resolves a concrete provider.  If all providers share one source
Makefile, the first provider (or the declared default variant) is selected and
a warning is logged.  Providers from different source Makefiles are rejected as
ambiguous, so prefer an explicit concrete name in that case.

## Feeds

```python
feeds=(
    Feed("packages", "https://git.openwrt.org/feed/packages.git"),
    Feed("luci", "https://git.openwrt.org/project/luci.git"),
    # Pin a feed instead of tracking its default branch:
    # Feed("luci", "https://git.openwrt.org/project/luci.git", commit="<40-hex>"),
    # Patch the luci checkout after `feeds update`:
    # Feed("luci", "https://git.openwrt.org/project/luci.git",
    #      src=PackageSourceCode().applyPatches("./patches/luci")),
    Feed("routing", "https://git.openwrt.org/feed/routing.git",
         branch="openwrt-24.10"),
    Feed.local("myfeed", "./myfeed"),   # import a local directory as src-link
)
```

- The recipe declares feeds; `feeds.conf` is generated from it (existing
  `feeds.conf` / `feeds.conf.default` is preserved when no feeds are declared).
- **All** declared feeds are updated with `./scripts/feeds update -a`, including
  feeds not referenced by any package.
- A feed with `commit=` is written as `url^<commit>`; after update its HEAD is
  verified against the declared commit.
- A feed with `branch=` is written as `url;branch`. Existing checkouts are
  switched to that branch (and given a tracking upstream) before
  `feeds update -a`; missing checkouts are cloned by the OpenWrt script. The
  checked-out branch is verified after update. `commit` and `branch` are
  mutually exclusive.
- `Feed.local(name, path)` imports an existing local directory as an OpenWrt
  `src-link` feed. The path is resolved at declaration time, must be a
  directory, and cannot carry a commit or branch. Packages from it are
  declared with `OpenWrtPackage(name, feed="myfeed")`.
- `Feed(..., src=PackageSourceCode())` carries source modifications that are
  applied to the checked-out feed tree right after `feeds update -a` and
  before feed packages are installed, so patched or added files are what
  `feeds install` and the build actually see. The same actions used for
  packages work here — `copyFiles`, `applyPatches`, `fetchUrl`,
  `fetchFromZip` — but they are rooted at `feeds/<name>` (or the declared path
  for `src-link` feeds) instead of a build directory. Do not use a git fetch
  with `dest=""`: it would replace the feed checkout itself. `applyPatches` is
  idempotent (already-applied patches are skipped), so re-running a build does
  not fail on the second pass. Because a patched checkout would make
  `git pull --ff-only` fail once upstream touches the same files, a `src-git`
  feed with `src` is reset (`git reset --hard`, `git clean -fd`) before
  `feeds update -a` when it carries local changes; the modifications are then
  re-applied, so the reset is lossless. `src-link` feeds are user-owned and are
  never reset. A feed whose directory is missing fails with an explicit
  "not checked out" error instead of silently creating it.
- Only declared packages are installed; `feeds install -a` is never used.
  Before any `feeds install` runs, every declared feed package is resolved
  against `feeds/<feed>.index`; all missing or ambiguous names are reported in
  one failure so an invalid name cannot silently leave a feed partially
  installed.

## In-tree honk build (Rust toolchain)

The Airpi recipe compiles `honk` **inside the OpenWrt tree**: the `daeuniverse`
feed's `honk/build.sh` runs during `make`, using OpenWrt's own gcc/g++ plus a
Rust toolchain.  That toolchain is not assumed to exist on the host — the
recipe prepares it:

The recipe only declares it; the logic lives in `honk/rustenv.py`:

```python
from honk.rustenv import HonkRustEnv

honk_rust_env = HonkRustEnv(
    source=lambda ctx: os.path.join(
        ctx.getBuildDir(), "op", "feeds", "daeuniverse", "honk", "src"
    ),
    rust_target="aarch64-unknown-linux-musl",
)

firmware = OpenWrt(..., buildEnv=honk_rust_env)
```

`OpenWrt(buildEnv=...)` adds a `准备构建工具链` step before `下载源码包` and
passes `buildEnv.env(ctx)` to every `make` invocation.

What `HonkRustEnv.prepare` installs under `.build/tools/honk-rust`:

| Item | Pin |
|------|-----|
| rustup | `1.28.2`, gnu build on glibc hosts / musl build on musl hosts (`x86_64` and `aarch64`, sha256 verified) |
| stable toolchain | channel from `<honk-src>/rust-toolchain.toml` |
| eBPF nightly + `rust-src`/`llvm-tools` | channel from `crates/honk-ebpf/rust-toolchain.toml` |
| target std | `aarch64-unknown-linux-musl` (constructor argument) |
| `bpf-linker` | `0.11.0`, sha256 verified on x86_64 Linux hosts |

Notes:

- Channels are read from the honk checkout, so bumping honk also bumps the
  toolchains; rustup and bpf-linker stay pinned here.
- Reruns are offline: existing rustup/toolchains/targets/bpf-linker are reused.
- A rustup built for another host (for example a musl build left over on a
  glibc machine) is replaced automatically; the Cargo registry cache is kept.
- Zig is **not** needed in-tree: `build.sh` wraps OpenWrt's `TARGET_CROSS`
  gcc/g++ itself. `honk/honk.py` keeps using Zig/SDK for standalone artifacts.
- The Rust-using steps still need network (crates.io and the doona archive that
  `build.sh` fetches); `CARGO_HOME` lives under `.build/tools/honk-rust/cargo`.
- The standalone `build-honk.py` artifact enables `native-ui`, so its
  `安装Doona UI` step fetches both pinned doona releases (sha256 verified) into
  `.build/tools/doona` and `.build/tools/doona-lite` and records
  `HONK_DOONA_DIR` in the builder's `_env`; `_build_core` merges `_env` into
  every cargo invocation.
- The firmware kernel must carry BTF: honk reads `/sys/kernel/btf/vmlinux`
  (fallback `/usr/lib/debug/boot/vmlinux`), so `extraConfig` sets
  `CONFIG_KERNEL_DEBUG_INFO=y`, `CONFIG_KERNEL_DEBUG_INFO_REDUCED=n` and
  `CONFIG_KERNEL_DEBUG_INFO_BTF=y`. `vmlinux-btf-builtin` is only an empty
  stand-in for the detached `vmlinux-btf` package on such a kernel.

## Local override packages

`override=True` on a local package does not delete core sources. Instead the
package is staged in `.build/local-feeds/<name>`, exposed through a generated
`src-link openwrt_local` feed, and installed with
`./scripts/feeds install -f -p openwrt_local <name>`. OpenWrt's `scan.awk`
filters the core source with the same directory basename.

Limitation: the local package directory name must match the core source
directory basename, otherwise the core source is not filtered and the build
fails with a duplicate-package error.

## Archive sources

`PackageSourceCode().fetchFromZip(url, dest="...")` downloads an archive and
extracts it into `dest` (a directory relative to `build_dir`). Supported
extensions are `.zip`, `.tar`, `.tar.gz`/`.tgz` and `.tar.xz`/`.txz`.

- The archive is downloaded to a temporary directory and extracted there
  first; the extracted tree is then merged into `dest`. The archive file is
  not kept. `getDest()` returns `dest`, so the extracted tree can be used as a
  source package.
- Extraction rejects absolute member paths, `..` components, link targets
  escaping `dest`, and device/fifo tar members. The archive's own relative
  paths are preserved (no top-level directory is stripped).
- `fetchFromZip` is a historical name; tar archives are supported too.

## Config source

A recipe can stage a seed configuration without naming the file:

```python
config=PackageSourceCode().fetchUrl(
    "https://example.com/x86_64_generic_defconfig"
),
```

- `OpenWrt(config=...)` accepts a `PackageSourceCode`. Its actions run in the
  dedicated staging directory `<workspace>/config`, not in the OpenWrt root.
- The framework picks the seed automatically:
  - a single file of any name is used;
  - if there are several files, `defconfig` then `.config` disambiguate;
  - otherwise the task fails and lists the candidates.
- The chosen file is moved to `<openwrt>/.config`; `filename="defconfig"` is
  not required.
- `config=None` ignores any existing `defconfig`/`.config` and generates from
  an empty base.

## Config generation

On the `配置` target the framework:

1. Moves the seed to `<openwrt>/.config` (if declared).
2. Appends target/profile selections and `CONFIG_PACKAGE_<name>=y` for every
   declared package.
3. Appends each package's own raw config lines:

```python
OpenWrtPackage("zlib", config="CONFIG_ZLIB_NG_OPTIMIZE=y"),
```

   These lines are appended verbatim; no `CONFIG_PACKAGE_` prefix is added.
4. Appends `OpenWrt(extraConfig="...")` verbatim, if non-empty.
5. Runs `make -s defconfig` (prefers `gmake` on macOS).
6. Validates target/profile, package selections, and explicit package/extra
   assignments.
7. Runs `scripts/diffconfig.sh` and writes `<workspace>/config.diff`.

`.packageinfo` `Config:` sections are Kconfig `source ...` fragments, not
`.config` assignments. `make -s prepare-tmpinfo` already puts them into
`tmp/.config-package.in`; selecting `CONFIG_PACKAGE_<name>=y` lets
`make defconfig` handle them. They are not appended raw to `.config`.

## Validation

After installing feeds and local packages the framework runs
`make -s prepare-tmpinfo` and reads `tmp/.packageinfo`:

- any duplicate `Package:` name is fatal;
- a normal local package must resolve to `package/<name>/Makefile`;
- an override local package must resolve to
  `package/feeds/openwrt_local/<name>/Makefile`;
- a feed package must resolve to `package/feeds/<feed>/...`; a virtual name
  must resolve to a provider from the declared feed;
- a bare name must resolve to a core or already installed feed package.

Nothing is overwritten silently; a name collision fails unless the package was
declared with `override=True`.

Package selections written into `.config` use the resolved concrete provider
name, so a virtual declaration never produces a nonexistent
`CONFIG_PACKAGE_<virtual>` symbol.

After `make defconfig` the generated `.config` is checked for the declared
target/subtarget/device and every declared package. Explicit assignments from
package `config=` and `extraConfig` must survive with their declared values.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The tests use local git repositories and temporary directories; no network is
required.

## Layout

```text
lib/
├── arguments.py             # ArgumentValidator (single-method argument checks)
├── build.py                 # BuildCtx, Step, BuildTarget, ConditionalSteps
├── executor.py              # retries, dry-run, target selection, CLI
├── package.py               # PackageSourceCode, Package, buildtarget
├── tools/                   # run (subprocess), git, download, copy, patch, archive, make
└── openwrt/
    ├── target.py            # OpenWrt target, conditions and validation
    ├── package.py           # OpenWrtPackage, FeedPackages
    ├── feeds.py             # Feed, Feeds, PackageIndex
    └── config.py            # seed, .config generation, make defconfig, diff

honk/
├── honk.py                  # out-of-tree honk-core build (OpenWrt SDK + Zig)
├── rustenv.py               # in-tree Rust toolchain for daeuniverse's build.sh
└── Makefile                 # local honk package Makefile (prebuilt-binary form)
```

## Known limitations

- Compilation and image collection are not implemented.
- No file lock; do not run two builds against the same `.build/` concurrently.
- Removing or changing a feed's commit may require deleting
  `.build/src/openwrt/feeds/<feed>`.
