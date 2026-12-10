# 在 OpenWrt 树内初始化 Rust 工具链以直接编译 honk

## Goal

让 Airpi 固件构建在 OpenWrt 树内直接编译 `honk`：由 recipe 准备 honk 所需的
宿主工具链（rustup 管理的 stable + eBPF nightly、`bpf-linker`），并在调用
`make` 时注入环境，使 `make` 一次跑完固件与 honk，不再依赖外部预置环境。

## Background（已核实，2026-12-10）

### 两套 honk 包，只有 daeuniverse 那套在树内编译

| 来源 | 编译方式 | 证据 |
|---|---|---|
| `kenzok8/openwrt-honk` HEAD `c01a072` | 不编译：`Build/Prepare` 解压预编译 core，`Build/Compile` 为空 | `honk/Makefile:93-103` |
| `daeuniverse/openwrt-packages` HEAD `2feceac` | 树内编译：`Build/Compile` 调 `honk/build.sh` | `honk/Makefile` + `honk/build.sh` |

`airpi_ap3000m.py:74-84` 声明了 daeuniverse feed 并用 `Feed(src=...)` 把 honk
源码拉到 `honk/src`；`:145-151` 安装 `luci-app-honk`，因此 `honk` 由依赖触发
构建。仓库当前没有为它准备任何宿主工具。

### `honk/build.sh` 的契约

1. PATH 上需要 cargo/rustc/rustup，且两个 `rust-toolchain.toml` 指定的
   toolchain 已安装（stable、eBPF nightly，含 `rust-src`/`llvm-tools`），
   `aarch64-unknown-linux-musl` 目标 std 可用。
2. PATH 上需要 `bpf-linker`。
3. 不需要 Zig：脚本自建 `openwrt-cc/openwrt-cxx` 包装器，底层是
   `TARGET_CROSS` 的 gcc/g++，只负责剥掉 CMake 注入的 `--target`。
4. 链接固定为 `-C link-self-contained=no -C target-feature=-crt-static`
   （动态链接 OpenWrt musl），且不得依赖 `libsystemd`。
5. 构建期联网：crates.io 与 `ci/fetch-doona.sh`（native-ui）。

### OpenWrt 自带 rust 不能替代

`feeds/packages/lang/rust` 是 `PKG_HOST_ONLY:=1` 的 stable 源码构建（rustc
1.96.0，耗时数十分钟），不含 nightly；eBPF 的 `-Zbuild-std=core` 必需 nightly。

## Requirements

- R1 新增 `honk/rustenv.py`，提供
  `HonkRustEnv.prepare(ctx)`（幂等安装 rustup、两个 toolchain、目标 std、
  `bpf-linker`）与 `HonkRustEnv.env(ctx)`（完整环境副本，注入 PATH /
  RUSTUP_HOME / CARGO_HOME，清除 RUSTFLAGS 类变量）。
- R2 toolchain 的 channel 取自 honk 源码树的 `rust-toolchain.toml` 与
  `crates/honk-ebpf/rust-toolchain.toml`，不在本仓库重复钉版本；rustup 与
  bpf-linker 的版本/sha256 在本模块钉死。
- R3 `OpenWrt` 新增可选 `buildEnv` 钩子：校验其具备 `prepare`/`env` 可调用；
  `编译` 目标新增条件步骤 `准备构建工具链`（位于 `下载源码包` 之前）；
  `_run_make_step` 在设置 `buildEnv` 时把 `env` 传给 `run_make`。
- R4 `airpi_ap3000m.py` 传入 `HonkRustEnv(source=...)`，source 指向
  `<openwrt>/feeds/daeuniverse/honk/src`。
- R5 不修改 daeuniverse 的 honk 包与 `build.sh`；不引入 Zig；不改动
  `honk/honk.py` 的树外 SDK 构建路径（仅将 `_read_channel` 与
  `_host_bpf_linker_asset` 提升为模块级函数供复用）。
- R6 所有失败以 `BuildResult` 返回；下载失败为 `recoverable`，钉版本/校验
  不符为 `fatal`；工具已就绪时不联网。

## Acceptance Criteria

- [ ] `python3 airpi_ap3000m.py --dry-run` 在 `编译` 目标中显示
      `准备构建工具链`，且位于 `下载源码包` 之前。
- [ ] Linux 上 `make package/feeds/daeuniverse/honk/compile` 完成 eBPF +
      honk-core 编译，产物 `readelf -d` 只出现 `libc.so`、`libgcc_s.so`、
      `libstdc++.so`。
- [ ] 第二次构建在工具齐备时跳过全部下载（`prepare` 幂等）。
- [ ] `python3 -m unittest discover -s tests -q` 仅剩既有
      `test_examples.test_airpi_example` 失败。
- [ ] 未设置 `buildEnv` 的 recipe 行为与现状完全一致。

## Key Decisions

| 决策 | 取值 | 理由 |
|---|---|---|
| 工具链放置 | recipe 准备到 `.build/tools/honk-rust` 并注入 `make` 环境 | 不改 OpenWrt 树、不改 honk 包；本地与 CI 一致 |
| Zig | 不引入 | `build.sh` 用 OpenWrt gcc/g++ 自建包装器，Zig 无消费者 |
| channel 来源 | honk 源码树的 `rust-toolchain.toml` | 与 `build.sh` 的假设一致，避免双份钉版本 |
| 目标架构 | `aarch64-unknown-linux-musl`（构造参数） | Airpi 为 aarch64；其他架构按需传参 |
| 与 honk.py 的关系 | 并行保留 | honk.py 继续产出独立 `honk-core` 制品 |

## Out of Scope

- 改造 `kenzok8/openwrt-honk` 或 `daeuniverse/openwrt-packages`。
- 把工具链做成 OpenWrt `tools/` 宿主工具或 host-only 包（已选方案 D）。
- 为 x86_64/armv7 目标预装 std（需要时通过 `rust_target` 参数扩展）。
- 离线构建（crates 与 doona 仍需网络，靠 `CARGO_HOME`/`dl` 缓存降重）。

## Risks / Deferred

- 首次构建下载量较大（rustup 两套 toolchain + bpf-linker，数百 MB），CI 时长上升。
- `make` 的失败信息来自 cargo，粒度较粗；`prepare` 阶段的问题会有明确报错。
- macOS 开发机无法验证真实编译，验收依赖 Linux CI。

## Artifacts

- `prd.md`（本文件）
- `design.md`：模块边界、`prepare`/`env` 契约、target 钩子改动、回滚点
- `implement.md`：实施顺序、验证命令、风险文件