# openwrt-build

Declarative Python framework that prepares an OpenWrt source tree, custom
feeds, packages and a seed configuration for a firmware build. This phase
covers source/feed preparation, archive extraction, config source staging and
package validation; it does not generate `.config`, run `make defconfig` or
run `make -j` yet.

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
BuildTarget("配置", ["准备源码", "更新/安装Feeds"]),
BuildTarget("编译", ["配置"]),
```

OpenWrt currently declares:

| Target | Contents |
| --- | --- |
| `准备源码` | 获取源码、校验目标、config 源、override 包暂存 |
| `更新/安装Feeds` | feeds 写入/更新/安装、本地包、包索引与校验 |
| `配置` | `准备源码` + `更新/安装Feeds` |
| `编译` | `配置`（目前没有额外编译步骤） |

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
- `--target 准备源码` only touches the source tree; `--target 配置` runs source
  plus feeds.
- `--dry-run` resolves the plan through `getBuildPlan()` and prints the target
  hierarchy, not a flat step list:

```text
dry-run: target 编译 (4 targets, 10 steps)
build dir: .build/src
target 编译
└─ target 配置
   ├─ target 准备源码
   │  ├─ 获取源码
   │  │  └─ would git fetch ...
   │  └─ 校验目标
   │     └─ would verify target x86/64
   └─ target 更新/安装Feeds
      ├─ 写入Feeds配置
      │  └─ would write feeds.conf
      ...
```

  Tree connectors show target/step nesting, `build_dir` is printed once, and
  `cwd:` only appears when a step changes directory. Colors are used only on a
  TTY (and honor `NO_COLOR`).

Everything is written under `.build/`:

```text
.build/
├── local-feeds/<name>/        # sources of override local packages (src-link feed)
└── src/openwrt/               # OpenWrt source tree
    ├── feeds.conf             # generated from the recipe
    ├── feeds/<feed>/          # all declared feeds are updated
    ├── defconfig              # optional staged config source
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

## Feeds

```python
feeds=(
    Feed("packages", "https://git.openwrt.org/feed/packages.git"),
    Feed("luci", "https://git.openwrt.org/project/luci.git"),
    # Feed("luci", "https://git.openwrt.org/project/luci.git", commit="<40-hex>"),
    Feed.local("myfeed", "./myfeed"),   # import a local directory as src-link
)
```

- The recipe declares feeds; `feeds.conf` is generated from it (existing
  `feeds.conf` / `feeds.conf.default` is preserved when no feeds are declared).
- **All** declared feeds are updated with `./scripts/feeds update -a`, including
  feeds not referenced by any package.
- A feed with `commit=` is written as `url^<commit>`; after update its HEAD is
  verified against the declared commit.
- `Feed.local(name, path)` imports an existing local directory as an OpenWrt
  `src-link` feed. The path is resolved at declaration time, must be a
  directory, and cannot carry a commit. Packages from it are declared with
  `OpenWrtPackage(name, feed="myfeed")`.
- Only declared packages are installed; `feeds install -a` is never used.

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

A recipe can stage a seed configuration in the OpenWrt tree:

```python
config=PackageSourceCode().fetchUrl(
    "https://example.com/x86_64_generic_defconfig",
    filename="defconfig",
),
```

- `OpenWrt(config=...)` accepts a `PackageSourceCode`. Its actions run with the
  OpenWrt root as `build_dir`, after the source tree has been laid out and
  before any feeds work.
- `fetchUrl(url, dest="", *, filename="", sha256="")` downloads one file and
  never unpacks it. `dest` is a directory relative to the OpenWrt root;
  `filename` overrides the URL basename.
- The canonical names are `<openwrt>/defconfig` (preferred seed) and
  `<openwrt>/.config`. Generation, validation and diff of `.config` are not
  implemented yet.

## Validation

After installing feeds and local packages the framework runs
`make -s prepare-tmpinfo` and reads `tmp/.packageinfo`:

- any duplicate `Package:` name is fatal;
- a normal local package must resolve to `package/<name>/Makefile`;
- an override local package must resolve to
  `package/feeds/openwrt_local/<name>/Makefile`;
- a feed package must resolve to `package/feeds/<feed>/...`;
- a bare name must resolve to a core or already installed feed package.

Nothing is overwritten silently; a name collision fails unless the package was
declared with `override=True`.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The tests use local git repositories and temporary directories; no network is
required.

## Layout

```text
lib/
├── build.py                 # BuildCtx, Step, BuildTarget, ConditionalSteps
├── executor.py              # retries, dry-run, target selection, CLI
├── package.py               # PackageSourceCode, Package, buildtarget
├── tools/                   # git, download, copy, patch, archive
└── openwrt/
    ├── target.py            # OpenWrt target, conditions and validation
    ├── package.py           # OpenWrtPackage, FeedPackages
    └── feeds.py             # Feed, Feeds, PackageIndex
```

## Known limitations

- `.config` generation, `make defconfig`, config validation and diff are not
  implemented; only the config source is staged.
- Compilation and image collection are not implemented.
- No file lock; do not run two builds against the same `.build/` concurrently.
- Removing or changing a feed's commit may require deleting
  `.build/src/openwrt/feeds/<feed>`.
