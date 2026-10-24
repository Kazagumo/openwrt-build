# openwrt-build 接手与改造计划

> 状态：已实施（源码/feeds/包/配置阶段，2026-10-24）
> 作者：接手方
> 日期：2026-10-23
> 适用范围：本仓库当前阶段（“包描述 + 源码拉取 + feeds 管理”），不含 OpenWrt 编译阶段

---

## 0. 如何使用本文档

- 本文档是本次接手的唯一计划来源，可直接修改。
- 修改方式建议：改动对应小节，并在 §14 修订记录里补一行；有分歧的条目在 §11 开放问题里标注。
- 计划获批前不落地代码；获批后按 §9 的顺序实施。

---

## 1. 项目定位与本期目标

### 1.1 项目定位

用 Python 声明式描述一个 OpenWrt 固件构建目标（源码版本、目标板、自定义 feed、要带的包、定制覆盖与补丁），并由一套可重试的执行器把源码、feed 包和本地包可靠地准备到位。当前仓库是通用框架，不是某个具体板子的私有脚本。

### 1.2 本期目标

在 Ubuntu 24.04 x86_64 上，完成 **OpenWrt 源码拉取 + 多 feeds + 软件包声明/落位/校验**：

1. 用 `Package` / `PackageSourceCode` 声明需要落盘的源码（本期主要是 OpenWrt 自身）。
2. 在 recipe 中声明多个自定义 feed：`Feed(name, url, commit=...)` 或 `Feed.local(name, path)`，生成 `feeds.conf`；**所有声明的 feed 都更新**，未被任何包引用的也更新；声明了 commit 的 feed 必须签出到该提交。
3. 用 `OpenWrtPackage`（继承 `Package`，`src` 可选）声明 OpenWrt 软件包：
   - 核心包 / feed 包：不拉源码，通过 `tmp/.packageinfo` 校验；
   - 本地包：普通包落位到 `package/<name>`；`override=True` 的本地包通过本地产生的 `src-link` feed + `feeds install -f` 落位到 `package/feeds/openwrt_local/<name>`，不删除核心目录；
   - 声明 `feed=` 的包，最终来源必须严格匹配该 feed。
4. 用 `lib/openwrt/feeds.py` 管理 feeds，并在 recipe 的 `packages` 参数中提供便捷方法：
   - `OpenWrtPackage.from_feed(feed, names: list[str], override=False)`：一次声明同一 feed 的多个包，返回 `FeedPackages`，可作为 `packages` 的一个元素；
   - `Feeds.update()` 一次性更新全部 feed（`scripts/feeds update -a`，包含未被引用的 feed）；
   - `Feeds.install(feed, packages, override=False)` 一次性执行一条安装命令，多个 feed 循环调用；
   - 只安装声明的包，不使用 `scripts/feeds install -a`。
5. 拉取后执行 `make -s prepare-tmpinfo`，以 `tmp/.packageinfo` 为唯一包索引。
6. 任何重名默认 `FATAL`；只有声明了 `override=True` 的包才允许覆盖，覆盖由 OpenWrt 自身的 `scan.awk`（feed 过滤核心源）保证，不做破坏性删除。
7. 本地包的 fetch/copy/apply 在**作用域化 `BuildCtx`** 中执行：
   - 普通本地包：`getBuildDir() == <openwrt>/package/<name>`；
   - override 本地包：`getBuildDir() == <workspace>/local-feeds/<name>`（src-link 的源目录）。
8. 提供 dry-run；不执行 `.config`、`make -j`、出镜像。
9. 用 generic x86_64（OpenWrt `x86/64` Generic）作为测试目标。

> 目录名说明：OpenWrt 源码树中的实际目录是 `package/`（口语中常说 packages），构建系统会递归扫描其中的 Makefile。本计划创建、校验、拷贝都使用 `package/`。

### 1.3 验收标准（Definition of Done）

| # | 验收项 | 判定方式 |
| --- | --- | --- |
| 1 | 单元测试全绿，且不依赖网络 | `python3 -m unittest discover -s tests -v` |
| 2 | dry-run 无副作用 | `python3 examples/x86_64_generic.py --dry-run` 后 `.build/` 不存在 |
| 3 | 拉取成功且版本正确 | Linux 上执行后 `git -C .build/src/openwrt rev-parse HEAD` 等于锁定 commit |
| 4 | 幂等 | 同一条命令连续执行两次都成功，第二次明显更快 |
| 5 | 多 feed 全部更新 | `feeds.conf` 中每个 feed（含未被引用的）都有 checkout；固定 commit 的 HEAD 与声明一致 |
| 6 | 批量安装 | `OpenWrtPackage.from_feed(...)` 一次声明一组；同一 feed 只触发一次 `feeds install -p <feed> <pkg>...` |
| 7 | 普通本地包落位 | `.build/src/openwrt/package/hello/Makefile` 存在 |
| 8 | override 本地包落位 | 走 `src-link` 本地 feed，最终来源为 `package/feeds/openwrt_local/<name>/Makefile` |
| 9 | feed 来源严格匹配 | `luci` 包来源位于 `package/feeds/luci/` |
| 10 | 重名即失败 | 未声明 override 的同名包 → FATAL；声明 override 后只剩声明来源 |
| 11 | 文档与基线 | README 可照做；仓库有首个提交 |

### 1.4 三类“包”的区分（本期核心约定）

| 形态 | 类 | 是否拉源码 | build_dir | 落位 / 校验 |
| --- | --- | --- | --- | --- |
| 通用源码包 | `Package` + `PackageSourceCode` | 是 | `.build/src/<dest>` | 通用工作区 |
| OpenWrt 普通本地包 | `OpenWrtPackage`（`src`/`path`，`override=False`） | 是 | `<openwrt>/package/<name>` | 直接放在 `package/<name>` |
| OpenWrt override 本地包 | `OpenWrtPackage`（`src`/`path`，`override=True`） | 是 | `<workspace>/local-feeds/<name>` | 经 `src-link` feed 安装到 `package/feeds/openwrt_local/<name>` |
| OpenWrt 核心/feed 包 | `OpenWrtPackage`（`feed` / 裸名） | 否 | 无 | 只查 `tmp/.packageinfo` |

- `OpenWrtPackage` **继承 `Package`**，`src` 可选；`Package` 没有 `description`。
- `OpenWrt.packages` 接受 `OpenWrtPackage`、`FeedPackages` 或字符串（字符串是 `OpenWrtPackage(name)` 的语法糖）。
- 覆盖是显式行为：`override=True` 才允许同名覆盖；默认任何重名都 `FATAL`。
- 同一 feed 的多个包用 `OpenWrtPackage.from_feed("luci", ["luci", "luci-ssl"])` 一次声明；它返回 `FeedPackages`，执行时展开并按 feed 合并为一次 install。

---

## 2. 现状审计（已核实）

### 2.1 版本库状态

- 仓库 `git init` 之后**没有任何提交**，`git status` 全部 untracked。
- `.gitignore` 只有一行 `./openwrt`，不是合法的忽略规则：`git check-ignore -v openwrt __pycache__` 返回非零，确认两者都未被忽略。
- 根目录 `openwrt/` 是手工 shallow clone（HEAD `a25fb07`，`grafted`），不是工具产物；体积约 164MB，`.git` 16MB。
- `__pycache__/`、`lib/__pycache__/`、`lib/tools/__pycache__/` 均存在且未被忽略。

### 2.2 代码状态

| 文件 | 现状 | 问题 |
| --- | --- | --- |
| `lib/build.py` | 只有结果码、`BuildResult`、`BuildCtx` 三个类型 | `BuildCtx.__build_dir` 从未赋值，`getBuildDir()` 必抛 `AttributeError`；没有执行器、没有日志、没有作用域概念 |
| `lib/package.py` | `PackageSourceCode` 用闭包实现 git/zip/copy/patch 四类动作 | 动作是裸 callable，无法描述、无法 dry-run；`Package.__init__` 是空实现；`Package.fetch()` 是临时执行器；`dest` 必填；有 `description` 参数但无实际用途 |
| `openwrt.py` | `OpenWrt(Package)` | 不调用父类构造；`name` 拼写为 `Openwrt`；`packages` 参数存了但从未使用；没有 `OpenWrtPackage`/`Feeds`/`Feed` |
| `airpi.py` | 声明 AP3000M 的 recipe | 引用不存在的 `Vendor/`、`Patches/`；目标路径 `op/packages/vendor` 不存在；`fetchFromGithub` 参数顺序不自然 |
| `lib/tools/*.py` | git / download / copy / patch 的底层封装 | 可用，但错误分类散落在闭包里，无法单独测试；clone 非原子；补丁不可重复应用 |

### 2.3 环境与 OpenWrt 事实

- 开发机：macOS arm64（Darwin 27.0），Python 3.14；未安装 Docker/Podman；本机只做开发与单测，完整流程在 Ubuntu 24.04 构建机验收。
- 本机 `openwrt/` 是 shallow clone（HEAD `a25fb07`），已包含 `airpi,ap3000m` 设备定义；锁定版本 `19a15f9…` 在该 clone 中不存在，工具必须自行拉取。
- 本机 `openwrt/tmp/.packageinfo` 已存在（macOS 缓存），包含 3219 个 `Package:` 条目；当前内核树无重复名称。
- OpenWrt 用 `find -L package -name Makefile` 递归发现包（`include/scan.mk`），`package/<name>/Makefile` 一层布局可被扫描。
- `make -s prepare-tmpinfo` 会重新扫描 `package/`（含 `package/feeds/`），生成 `tmp/.packageinfo`；核心包、本地包、已安装 feed 包的统一索引在这里。
- `scripts/feeds install` 内部会先执行 `make -s prepare-tmpinfo OPENWRT_BUILD=`；安装后再跑一次显式 `prepare-tmpinfo` 才能反映新 symlink。
- `feeds.conf` 支持 `src-git <name> <url>^<commit>`：脚本会解析 `^`，用 shallow clone + fetch + checkout 固定提交；后续 update 会跳过已固定的 feed。也支持 `src-link <name> <path>`，用于把本地目录作为 feed。
- `scripts/feeds install -f` 会覆盖核心包：它把 feed 源以 symlink 放进 `package/feeds/<feed>/`，`include/scan.awk` 按源目录 basename 过滤掉同名核心源并写入 `Override:`；不使用 `-f` 时脚本只警告并跳过。
- `include/scan.awk` 的过滤依据是**源目录的 basename**：本地 override 包目录名必须与核心源目录名一致，才能自动过滤。
- `feeds.conf` 不存在时，`scripts/feeds` 自动回退到 `feeds.conf.default`。
- 本机 `feeds/` 目前只有 `base -> ../package`；`package/feeds/` 不存在，尚未安装过 feed 包。

---

## 3. 范围边界

### 3.1 本期实现（In Scope）

- 源码声明模型：`Package` / `PackageSourceCode`。
- config 源获取：`OpenWrt(config=PackageSourceCode()...)`；动作在 `<workspace>/config` 暂存目录执行；自动选择单个文件或 `defconfig`/`.config`，并重命名为 `<openwrt>/.config`。
- 配置生成：target/profile + 已声明 package 选择 + package 自带 config + `extraConfig`，运行 `make defconfig`，校验 `.config` 并生成 `config.diff`。
- 自定义 feed 声明：`Feed(name, url, commit=...)`（`src-git`）与 `Feed.local(name, path)`（`src-link` 导入本地目录）；生成 `feeds.conf`；所有 feed 全量更新；commit 固定与校验。
- OpenWrt 软件包声明：`OpenWrtPackage(Package)`，`src` 可选，新增 `override`。
- recipe 便捷声明：`OpenWrtPackage.from_feed(feed, names: list[str], override=False) -> FeedPackages`，作为 `packages` 的一个元素携带同一 feed 的多个包。
- feeds 管理（`lib/openwrt/feeds.py`）：
  - 写 `feeds.conf`（声明的 git feed + 本地 `src-link` feed）；
  - `scripts/feeds update -a`（包含未被引用的 feed）；
  - `install(feed, packages, override=False)`：一次调用安装同一 feed 的多个包；
  - 解析 `feeds/<feed>.index` 与 `tmp/.packageinfo`。
- 本地包两种落位：
  - 普通：`<openwrt>/package/<name>`；
  - override：`<workspace>/local-feeds/<name>` + `src-link openwrt_local` + `feeds install -f -p openwrt_local`。
- 作用域化执行：本地包在对应 build_dir 中执行 fetch/copy/apply。
- `make -s prepare-tmpinfo` 作为包索引生成步骤。
- 重名校验：任何 `Package:` 重名 → `FATAL`；只有 `override=True` 的包允许通过 feed 覆盖机制消除冲突。
- 执行器：重试、dry-run、日志、退出码。
- 测试、README、首个基线提交。

### 3.2 本期不做（Out of Scope）

- `make -j`、工具链编译、镜像生成、产物收集。
- CI（GitHub Actions）、制品上传、发布。
- AP3000M 的 Vendor/Patches 实际内容。
- 非 git feed（svn/hg/bzr 等）；本地 feed 仅用 `src-link`。
- 包依赖图求解（依赖交给 OpenWrt / `scripts/feeds` 处理）。

---

## 4. 目录结构与数据流

### 4.1 目标结构

```text
openwrt-build/
├── PLAN.md
├── README.md
├── .gitignore
├── examples/
│   ├── x86_64_generic.py
│   ├── airpi_ap3000m.py
│   └── packages/hello/Makefile
├── lib/
│   ├── __init__.py
│   ├── arguments.py                 # ArgumentValidator（统一参数校验）
│   ├── build.py                     # 结果码、BuildResult、Step、BuildCtx（scoped）
│   ├── executor.py                  # 执行 + 重试 + argparse
│   ├── package.py                   # PackageSourceCode、Package
│   ├── tools/                       # git/download/copy/patch/archive/make
│   └── openwrt/
│       ├── __init__.py              # 导出 OpenWrt、OpenWrtPackage、FeedPackages、Feed、Feeds、PackageIndex
│       ├── target.py                # OpenWrt
│       ├── package.py               # OpenWrtPackage
│       ├── feeds.py                 # Feed、Feeds、PackageIndex、PackageEntry
│       └── config.py                # seed、.config、make defconfig、校验、diff
├── tests/
│   ├── __init__.py
│   ├── test_build.py
│   ├── test_package.py
│   ├── test_openwrt_package.py
│   ├── test_feeds.py
│   ├── test_openwrt.py
│   ├── test_executor.py
│   ├── test_examples.py
│   ├── test_openwrt_config.py
│   └── test_tools_{git,download,copy,patch,archive}.py
├── .build/
│   ├── config/                      # seed 暂存目录（重命名后删除）
│   ├── config.diff                  # diffconfig 输出
│   ├── local-feeds/<name>/          # override 本地包的源目录（src-link 目标）
│   └── src/openwrt/
│       ├── .config                  # 生成的完整配置
│       ├── feeds.conf               # 由 recipe 生成
│       ├── feeds/<feed>/            # 全量 update 的 checkout / src-link
│       ├── package/<name>/          # 普通本地包
│       ├── package/feeds/<feed>/    # feeds install 的 symlink
│       └── tmp/.packageinfo
└── openwrt/                         # 现有参考 checkout，忽略
```

### 4.2 数据流

```text
recipe
  └─ OpenWrt(src=..., feeds=(Feed(...),), packages=(OpenWrtPackage|str, ...))
       └─ buildtarget = [BuildTarget(...), ...]
            └─ callBuildTarget("编译")
                 └─ getSteps(["编译"])
                      ├─ 展开目标；ConditionalSteps 按条件包含/跳过
                      ├─ 按名称调用 @build_step 步骤工厂
                      ├─ 配置阶段：seed 重命名 -> 生成 .config -> make defconfig
                      │             -> 校验 -> diffconfig
                      └─ executor：scope 进目录、叶子重试、dry-run 零副作用
```

---

## 5. 详细设计

### 5.1 模型层：`lib/build.py`

```python
BUILD_SUCCESS = 0
BUILD_FAIL_RECOVERABLE = 1
BUILD_FAIL_UNRECOVERABLE = 2
BUILD_FATAL = 3

class Step:
    description: str
    run: Callable[[BuildCtx], BuildResult] | None
    scope: Callable[[BuildCtx], str] | None
    children: tuple["Step", ...]

class BuildResult:
    result: int
    fail_msg: str
    retry_step: Step | None

class BuildCtx:
    def __init__(self, workspace: str = ".build", *,
                 build_dir: str | None = None,
                 dry_run: bool = False, retries: int = 3)
    def getWorkspace(self) -> str
    def getBuildDir(self) -> str           # 默认 <workspace>/src
    def scoped(self, build_dir: str) -> "BuildCtx"

class ConditionalSteps:
    def __init__(self, steps: list[str], *,
                 when: bool | Callable[[], bool] = True)
    steps: list[str]
    when: bool | Callable[[], bool]
    def is_enabled(self) -> bool

class BuildTarget:
    def __init__(self, target_name: str,
                 target_steps: list[str | ConditionalSteps])
    target_name: str
    target_steps: list[str | ConditionalSteps]

class BuildPlanStep:
    step_name: str
    steps: tuple[Step, ...]
    def iter_steps(self) -> Iterator[Step]

class BuildPlanTarget:
    target_name: str
    entries: tuple[BuildPlanStep | BuildPlanTarget, ...]
    def iter_steps(self) -> Iterator[Step]
    def iter_targets(self) -> Iterator[BuildPlanTarget]

def build_step(name: str) -> Callable
```

- `ConditionalSteps` 把同条件、连续的步骤合并；`getSteps()` 展开目标时每个组只求值一次条件。
- `BuildTarget` 的条目可以是步骤名、前面定义过的目标名或 `ConditionalSteps`。
- `BuildPlanTarget`/`BuildPlanStep` 是 `getBuildPlan()` 的解析结果，供 dry-run 显示目标层级；`iter_steps()` 可扁平化为 `Step`。
- `@build_step` 只把名称写到方法元数据，由 `Package` 扫描注册。

- `getBuildDir()` 是 fetch/copy/apply 落盘的唯一依据；本地包/本地 feed 通过 `scoped()` 定位。
- `Step.scope` 由执行器统一 `makedirs` + 切换；`Step.children` 让多步动作成组出现。

### 5.1.1 参数校验：`lib/arguments.py`

```python
class ArgumentValidator:
    def validate(
        self,
        value: object,
        name: str,
        expected: type | tuple[type, ...] | None = None,
        *,
        optional: bool = False,
        non_empty: bool = False,
        choices: Sequence[object] | None = None,
        pattern: str | re.Pattern[str] | None = None,
        item: type | tuple[type, ...] | None = None,
        unique: bool = False,
        directory: bool = False,
        error: type[Exception] = ValueError,
    ) -> object
```

- 只有 `validate` 一个公开方法；期望类型作为 `expected` 参数传入，不再为 `str`/`bool`/`int`/`list` 分别建方法。
- `optional` 接受 `None`；`non_empty` 拒绝空串/空列表；`choices`/`pattern` 做枚举与正则；`item`/`unique` 校验列表元素；`directory` 校验目录并返回绝对路径。
- 默认 `ValueError`，类型不匹配需要 `TypeError` 时由调用方传 `error=TypeError`。
- 跨字段约束（互斥、依赖、保留名、`src` 是否有动作等）仍留在调用点。

### 5.2 通用源码包：`lib/package.py`

```python
class PackageSourceCode:
    def fetchFromGit(self, repo_url: str, dest: str = "", *, commit: str = "", tag: str = "") -> "PackageSourceCode"
    def fetchFromGithub(self, owner: str, repo: str, dest: str = "", *, rev: str = "") -> "PackageSourceCode"
    def fetchUrl(self, url: str, dest: str = "", *, filename: str = "", sha256: str = "") -> "PackageSourceCode"
    def fetchFromZip(self, url: str, dest: str = "", *, sha256: str = "") -> "PackageSourceCode"
    def copyFiles(self, source: str, dest: str = "") -> "PackageSourceCode"
    def applyPatches(self, patch: str, dest: str = "") -> "PackageSourceCode"
    def getActions(self) -> list[Step]
    def getDest(self) -> str | None

class Package:
    def __init__(self, name: str, src: PackageSourceCode | None = None,
                 *, depends: tuple[str, ...] = ())
    buildtarget: list[BuildTarget]
    def getBuildTarget(self, name: str) -> BuildTarget
    def getBuildTargets(self) -> tuple[BuildTarget, ...]
    def default_buildtarget(self) -> BuildTarget | None
    def getBuildPlan(self, names: list[str]) -> list[BuildPlanTarget | BuildPlanStep]
    def getSteps(self, names: list[str]) -> list[Step]
    def getActions(self) -> list[Step]   # 兼容别名
```

- 基类默认 `BuildTarget("准备源码", ["获取源码"])`；`@build_step("获取源码")` 返回 `src.getActions()`。
- `getBuildPlan()` 解析目标/步骤树，条件为假时跳过整组；`getSteps()` 用 `iter_steps()` 扁平化同一棵树，二者不会出现顺序差异。
- `getSteps()` 只接受 `list[str]`；步骤名调用工厂，目标名递归展开，`ConditionalSteps` 条件为假时整组跳过。
- `getActions()` 取默认（最后一个）目标并调用 `getSteps([name])`，作为兼容别名保留。
- 目标只能引用前面定义过的目标；重复/向前引用/目标名与步骤名冲突均在声明期 `ValueError`。
- 步骤工厂返回 `Step`、`list[Step]`、`tuple[Step, ...]` 或 `None`/`[]`；其他类型 `TypeError`。

- `fetchFromGit`/`fetchFromGithub` 的 `dest` 省略时按仓库名落盘（与 `git clone <url>` 一致）；其余动作 `dest=""` 仍表示当前 build_dir（归一化为 `.`）。
- 非空 `dest` 拒绝绝对路径、`..`、前导 `-`。
- `commit` 优先于 `tag`；ref 为空表示默认分支。
- `fetchFromZip` 下载压缩包并按扩展名解压到 `dest`：支持 `.zip`、`.tar`、`.tar.gz`/`.tgz`、`.tar.xz`/`.txz`；先下载到临时目录、校验路径后解压，再把内容合并进 `dest`，压缩包本身不保留；`getDest()` 指向 `dest`。
- `fetchUrl` 只下载单个文件，不解压；`dest` 为相对 build_dir 的目录（`""` 表示当前 build_dir），本地文件名默认取 URL 最后一段，可用 `filename` 覆盖（只允许单层文件名）。
- `fetchUrl` 不设置 `getDest()`，避免把文件路径当成源码树目录；config 文件的位置由约定的文件名确定。
- **无 `description` 参数**；删除 `Package.fetch()`。

### 5.3 OpenWrt 软件包：`lib/openwrt/package.py`

```python
class PackageResolution:
    status: str          # "local" | "local-feed" | "core" | "feed" | "collision" | "missing"
    location: str = ""
    detail: str = ""

class FeedPackages:
    def __init__(self, feed: str, names: list[str], *, override: bool = False)
    def expand(self) -> tuple[OpenWrtPackage, ...]

class OpenWrtPackage(Package):
    @classmethod
    def from_feed(cls, feed: str, names: list[str], *,
                  override: bool = False) -> FeedPackages
    def __init__(self, name: str, src: PackageSourceCode | None = None, *,
                 feed: str | None = None, path: str | None = None,
                 override: bool = False)
    kind: str            # "source" | "manual" | "feed" | "auto"
    def is_local(self) -> bool
    def is_local_override(self) -> bool
    def expected_source(self) -> str | None
    def config_name(self, index: "PackageIndex") -> str
    def resolve(self, index: "PackageIndex") -> PackageResolution
```

- `FeedPackages` 只是同一 feed 多个包的声明组；`expand()` 产出等价的 `OpenWrtPackage` 列表。
- `from_feed(feed, names: list[str], override=False)` 校验 feed/名称非空、names 为非空列表且内部不重复，否则 `ValueError`。
- `OpenWrt.packages` 接受 `OpenWrtPackage | FeedPackages | str`；执行前统一展开为 `OpenWrtPackage`。

- 四种形态：`src`、`path`、`feed`、裸名（auto）；`src`/`path`/`feed` 至多一个。
- `override=True` 只允许用于 `source` / `manual` / `feed`；`auto + override` → `ValueError`。
- 普通本地包（`override=False`）：落位 `<openwrt>/package/<name>`，期望来源 `package/<name>/Makefile`。
- override 本地包（`override=True`）：源目录 `<workspace>/local-feeds/<name>`，经 `src-link` 本地 feed 安装，期望来源 `package/feeds/openwrt_local/<name>/Makefile`。
- feed 包（`override` 可 true/false）：期望来源位于 `package/feeds/<feed>/`；名字可以是 `Provides:` 虚拟包，`config_name(index)` 解析到声明 feed 内的具体 provider。
- 裸名（auto）：必须在最终 `.packageinfo` 中存在；可为核心包或已安装 feed 包；缺失 → `FATAL`（提示显式 `feed=`）。
- `config_name(index)`：本地包返回自身名字；feed/auto 通过 `PackageIndex.select()` 返回具体 `CONFIG_PACKAGE_*` 符号，虚拟名解析到 provider。
- `resolve(index)` 只做分类；严格的来源前缀校验在 `OpenWrt.validate_packages` 中完成。

### 5.4 feeds 管理：`lib/openwrt/feeds.py`

```python
LOCAL_FEED = "openwrt_local"          # 保留名，禁止在 Feed 中重复

class Feed:
    def __init__(self, name: str, url: str, *, commit: str = "",
                 branch: str = "", type: str = "src-git")
    @classmethod
    def local(cls, name: str, path: str) -> "Feed"    # src-link 本地目录
    @property
    def is_local(self) -> bool
    def conf_line(self) -> str        # src-git <name> <url>^<commit> / <url>;<branch>

class PackageEntry:
    name: str
    source_makefile: str
    feed: str | None
    provides: tuple[str, ...] = ()
    build_variant: str = ""
    default_variant: str = ""
    @property
    def is_core(self) -> bool: ...

class PackageIndex:
    entries: dict[str, tuple[PackageEntry, ...]]
    provides: dict[str, tuple[PackageEntry, ...]]
    @classmethod
    def load(cls, path: str) -> "PackageIndex"
    def find(self, name: str) -> tuple[PackageEntry, ...]
    def providers(self, name: str) -> tuple[PackageEntry, ...]
    def select(self, name: str, *, feed: str | None = None) -> PackageEntry
    def duplicates(self) -> dict[str, tuple[PackageEntry, ...]]

class Feeds:
    def __init__(self, openwrt_root: str, workspace: str,
                 declared: tuple[Feed, ...] = ())
    def write_conf(self, local_feed_dir: str | None = None) -> BuildResult
    def configured_feeds(self) -> dict[str, str]
    def switch_branches(self) -> BuildResult        # update 前切换已有 checkout
    def update(self) -> BuildResult                 # switch_branches -> scripts/feeds update -a
    def verify_commits(self) -> BuildResult         # 固定 commit 与声明 branch
    def available(self, feed: str) -> PackageIndex
    def check_install(self, feed: str, packages: Sequence[str]) -> list[str]
    def install(self, feed: str, packages: Sequence[str], *,
                override: bool = False) -> BuildResult
    def prepare_tmpinfo(self) -> BuildResult
    def packageinfo(self) -> PackageIndex
```

#### 自定义 feed 与 `feeds.conf`

- recipe 通过 `OpenWrt(feeds=(Feed(...), ...))` 声明；多个 feed 按声明顺序写入。
- 声明列表非空时覆盖写 `<openwrt>/feeds.conf`；为空时保留现有 `feeds.conf`（不存在则用 `feeds.conf.default`）。
- 有 override 本地包时，追加：
  ```
  src-link openwrt_local <workspace>/local-feeds
  ```
  - 路径必须是绝对路径且不含空白（`feeds.conf` 以空白分隔字段）。
  - `LOCAL_FEED = "openwrt_local"` 为保留名；`Feed` 不得使用它。
- `commit` 必须是 7–40 位十六进制，仅允许 `src-git`，写成 `<url>^<commit>`。
- `branch` 仅允许 `src-git`，写成 `<url>;<branch>`；与 `commit` 互斥。branch 不得包含空白、`;`、`^`、`:`、`*`、`?`、`[`、`\`、`~`，不得以 `-` 开头或包含 `..`。
- `switch_branches()`：对 `self.declared` 中带 branch 且已存在的 `feeds/<name>` 执行 `switch_branch`；仓库不存在时跳过，由 `scripts/feeds update -a` 按 `;branch` 初始 clone。
- 本地 feed 用 `Feed.local(name, path)`（等价于 `Feed(name, path, type="src-link")`）：
  - `path` 在声明期解析为绝对路径，必须是存在的目录；
  - 不允许 `commit` 或 `branch`；路径不得含空白；
  - 生成 `src-link <name> <abs path>`，由 `scripts/feeds update -a` 建立 symlink 并生成索引；
  - 本地 feed 的包可以用 `OpenWrtPackage(name, feed=...)` 声明，`override=True` 时安装带 `-f`。
- 写入后先 `switch_branches()`，再执行 `scripts/feeds update -a`：
  - **所有** feed 都更新，包括没有任何包引用的 feed；
  - `src-link` feed 由脚本建立 symlink 并生成索引。
- `verify_commits()`：解析最终 `feeds.conf`，对带 `^<sha>` 的 feed 用 `git -C feeds/<name> rev-parse HEAD` 校验；对声明 branch 的 feed 用 `rev-parse --abbrev-ref HEAD` 校验当前分支；不一致 `FATAL`。

#### 一次性安装同一 feed 的多个包

```python
feeds.install("luci", ["luci", "luci-ssl"])
feeds.install("packages", ["curl", "wget-ssl"])
feeds.install("openwrt_local", ["dropbear"], override=True)
```

- 每个调用只执行一条命令：`./scripts/feeds install [-f] -p <feed> <pkg>...`。
- recipe 侧用 `OpenWrtPackage.from_feed("luci", ["luci", "luci-ssl"])` 声明；`OpenWrt` 展开后按 feed 合并成上述一次调用。
- `check_install(feed, names)` 用 `available(feed).select(name, feed=feed)` 逐个确认：普通包、`Provides:` 虚拟包均可安装；同名多条、跨 feed、缺失或歧义全部收集后一次返回。
- `install()` 先调用 `check_install`；有错误则 `FATAL`，不执行子进程。`OpenWrt` 在所有 feed 组安装前统一预检，避免出现部分组已安装的状态。
- 虚拟名原样传给 `scripts/feeds install`（由 OpenWrt 解析到 provider source）；只有 `override=True` 的批次加 `-f`。
- 不使用 `scripts/feeds install -a`；多个 feed 由 `OpenWrt` 循环调用，同一 feed 的普通批次与 override 批次各一次。

#### 索引

- `packageinfo()` 解析 `tmp/.packageinfo`；`available()` 解析 `feeds/<feed>.index`。
- `PackageIndex.load()` 按 `Source-Makefile:` / `Package:` 分块，收集 `Provides:`、`Build-Variant:`、`Default-Variant:`；`feed` 由 `package/feeds/<feed>/...` 或 `feeds/<feed>/...` 推导。
- `Provides:` 中的 `@...` ABI 名被忽略，只索引可安装的真实包名；`providers(name)` 返回 provider，`select(name, feed=...)` 选择具体包。
- `select()` 规则：普通包优先；虚拟包单 provider 直接返回；同一 source 多 provider 优先默认变体，否则取索引首个并 warning；不同 source 多 provider → `PackageLookupError`。
- `duplicates()` 返回所有重名；调用方视为 `FATAL`。

### 5.5 OpenWrt 目标：`lib/openwrt/target.py`

```python
class OpenWrt(Package):
    def __init__(self, src: PackageSourceCode, *,
                 target: str, subtarget: str, profile: str,
                 config: PackageSourceCode | None = None,
                 extraConfig: str = "",
                 feeds: tuple[Feed, ...] = (),
                 packages: tuple[OpenWrtPackage | FeedPackages | str, ...] = ())
    buildtarget: list[BuildTarget]
    def has_config(self) -> bool
    def has_feeds(self) -> bool
    def has_feed_packages(self) -> bool
    def has_overrides(self) -> bool
    def has_normal_local_packages(self) -> bool
    def has_packages(self) -> bool
    def has_extra_config(self) -> bool
    def needs_feeds(self) -> bool
    def feed_packages(self) -> tuple[OpenWrtPackage, ...]
    def local_packages(self) -> tuple[OpenWrtPackage, ...]
    def local_override_packages(self) -> tuple[OpenWrtPackage, ...]
```

- 调用 `super().__init__("openwrt", src)`。
- `packages` 接受 `OpenWrtPackage`、`FeedPackages`、`str`；`str` → auto；`FeedPackages` 展开为多个 feed/override 相同的 `OpenWrtPackage`。
- 声明期校验：target/subtarget/profile 必填且非空；名称、feed 存在性、互斥、override 合法性、展开后重复声明。
- `config` 可选；非空时必须是 `PackageSourceCode` 且至少有一个动作，否则 `TypeError` / `ValueError`。
- config 动作使用 `<workspace>/config` 暂存目录；动作产出的单个文件，或 `defconfig`/`.config`，会被自动重命名为 `<openwrt>/.config`。recipe 不需要写 `filename="defconfig"`。
- `extraConfig` 是原始 `.config` 文本，追加在 package 自带 config 之后、`make defconfig` 之前。
- feeds install 按 `(feed, override)` 分组：同一组只调用一次 `Feeds.install(feed, names, override=...)`；`from_feed` 声明的组天然落入同一组。
- OpenWrt 声明四个目标：
  - `准备源码`：`获取源码`、`校验目标`、条件性的 `准备配置源`/`暂存覆盖包`；
  - `更新/安装Feeds`：条件性的写入/更新/校验/安装 feeds、覆盖包安装、本地包、索引与校验；
  - `配置`：`准备源码`、`更新/安装Feeds`、条件性的 `准备Seed配置`、`生成配置`、条件性的 `追加ExtraConfig`、`make defconfig`、`校验配置`、`生成配置Diff`；
  - `编译`：`["配置"]`。
- 条件直接写在目标声明中：

```python
BuildTarget("更新/安装Feeds", [
    ConditionalSteps(
        when=self.needs_feeds,
        steps=["写入Feeds配置", "更新Feeds"],
    ),
    ConditionalSteps(when=self.has_feeds, steps=["校验Feeds提交"]),
    ConditionalSteps(when=self.has_feed_packages, steps=["安装Feeds包"]),
    ConditionalSteps(when=self.has_overrides, steps=["安装覆盖包"]),
    ConditionalSteps(
        when=self.has_normal_local_packages,
        steps=["准备本地包"],
    ),
    ConditionalSteps(when=self.has_packages, steps=["生成包索引", "校验包"]),
])
```

- `needs_feeds` 与旧 `getActions()` 表达式一致：`has_feeds() or has_feed_packages() or has_overrides()`。
- 条件方法无副作用；`ConditionalSteps` 展开时求值一次。
- 直接点名单个步骤时绕过目标条目条件；通过目标名（`准备源码`/`配置`/`编译`）获得带条件的组合。
- `OpenWrt` 不重写 `getActions()`，继承 `Package` 的兼容别名。
- `feeds.conf` 写入位置在 OpenWrt 树内，随 `.build/` 一起丢弃。

### 5.5.1 配置阶段（`lib/openwrt/config.py`）

```python
class OpenWrtPackage(Package):
    def __init__(..., config: str = "")

class OpenWrt(Package):
    extraConfig: str
    def has_extra_config(self) -> bool
```

- `OpenWrtPackage.config` 是原始 `.config` 文本，不自动加 `CONFIG_PACKAGE_` 前缀；通常为 `CONFIG_X=value`。
- 流程：
  1. `准备配置源`：
     - 删除 `<workspace>/config`；
     - 在 `<workspace>/config` 中执行 config 源的 actions。
  2. `准备Seed配置`（条件 `has_config`）：
     - 选择 `<workspace>/config` 中的 `defconfig`（优先）或 `.config`；
     - 没有约定名时，若只有一个普通文件则选它；
     - 多个文件且无约定名 -> `FATAL`，列出候选；
     - 空文件/缺失 -> `FATAL`；
     - 将选中文件移动为 `<openwrt>/.config`，成功后删除暂存目录。
  3. `生成配置`：
     - 保留 `.config` seed 内容；
     - 追加 `CONFIG_TARGET_<target>=y`、`CONFIG_TARGET_<target>_<subtarget>=y`、`CONFIG_TARGET_<target>_<subtarget>_DEVICE_<profile_slug>=y`；
     - 追加每个声明包解析后的 `CONFIG_PACKAGE_<concrete_name>=y`（虚拟包使用 provider）；
     - 追加每个包的 `OpenWrtPackage.config` 原文；
     - 解析发生在步骤运行时，读取最终 `tmp/.packageinfo`；虚拟包歧义/缺失 → `FATAL`。
  4. `追加ExtraConfig`（条件 `has_extra_config`）：原文追加 `extraConfig`。
  5. `make defconfig`：优先 `gmake`，执行 `make -s defconfig`。
  6. `校验配置`：解析 `.config`，检查 target/subtarget/device、每个包、package/extra 的显式赋值。
  7. `生成配置Diff`：运行 `scripts/diffconfig.sh`，输出 `<workspace>/config.diff`；macOS 用 `make -> gmake` PATH shim。
- `.packageinfo` 的 `Config:` 是 Kconfig `source` 片段，`prepare-tmpinfo` 已写入 `tmp/.config-package.in`；不直接追加到 `.config`。
- `profile_slug = re.sub(r"[^a-z0-9]+", "_", profile.lower()).strip("_")`。

### 5.6 校验（`OpenWrt.validate_packages`）

输入：OpenWrt 根目录、声明包列表。

1. `index = Feeds(...).packageinfo()`；缺失/空 → `FATAL`。
2. `dups = index.duplicates()`：任何重名 → `FATAL`，列出每个冲突的 `Source-Makefile`。
   - 覆盖通过 `feeds install -f` + `scan.awk` 在索引生成前完成；这里不再做删除式清理。
3. 逐个声明包：
   - 普通本地包：恰好 1 条，`Source-Makefile == package/<name>/Makefile`。
   - override 本地包：恰好 1 条，`Source-Makefile == package/feeds/openwrt_local/<name>/Makefile`。
   - feed 包：`PackageIndex.select(name, feed=<feed>)` 命中 1 条；普通名或 `Provides:` provider 均可，provider 必须属于声明 feed。
   - auto：`select(name)` 命中 1 条，来源为 `package/` 或 `package/feeds/<feed>/`。
   - 不满足 → `FATAL`，消息包含实际 `Source-Makefile` 与期望。
4. 打印每个包的状态与来源。

覆盖限制：

- `scan.awk` 按源目录 basename 过滤核心；本地 override 包的目录名（= `name`）必须与核心源目录 basename 一致。
- 若核心包由多包 Makefile 定义且目录名不同，覆盖会留下重名 → `FATAL`；用户需把本地包目录命名为核心源目录名。
- 不删除任何核心源；失败的 override 不会破坏树。

### 5.7 工具层（外部命令统一走 `lib/tools/run.py`）

**`lib/tools/run.py`**

- `run(args, *, cwd, timeout, env, operation)`：无 shell 执行；缺可执行文件返回 127，超时返回 124。
- `failure_reason` / `error_detail`：stderr 优先、空白压缩、尾部截断（默认 800 字符）的统一错误文案。
- `find_program(*names)` / `missing_result(args, message)`：PATH 查找与合成的 127 结果。
- 其余工具模块不再直接调用 `subprocess`。

**`lib/tools/git.py`**

- `run_git` / `git_error_detail` 基于 `run.py`。
- `fetch_repo(url, dest, ref) -> BuildResult`：origin 校验、空目录清理、非 git 目标或 origin 不匹配时默认删除并保留警告提示、`.partial` 原子落位；网络失败 `RECOVERABLE`，ref 不存在 `UNRECOVERABLE`，缺 git `FATAL`。
- `is_tracked(repo_root, relative_path) -> bool`。
- `head_commit(repo_dir) -> str | None`。
- `current_branch(repo_dir) -> str | None`：`rev-parse --abbrev-ref HEAD`，detached 返回 `None`。
- `switch_branch(repo_dir, branch) -> BuildResult`：fetch 指定远端分支到 `refs/remotes/origin/<branch>`，切换/创建本地分支，并通过 `branch.<name>.remote`/`merge` 设置 upstream；checkout 冲突 `FATAL`，不做 reset。

**`lib/tools/make.py`**

- `find_make()`：优先 `gmake`（macOS），否则 `make`。
- `run_make(cwd, *args)`：执行 `make -s ...`；缺 make 返回 127，超时返回 124。
- `gnu_make_env()`：为 `scripts/diffconfig.sh` 提供临时的 `make -> gmake` PATH shim，退出时自动清理。

**`lib/tools/download.py`**：下载器选择、原子下载、可选 sha256；下载器进程走 `run.py`。
**`lib/tools/archive.py`**：按扩展名解压 zip/tar/tar.gz/tar.xz，拒绝绝对路径、`..`、越界链接与设备文件。
**`lib/tools/copy.py`**：覆盖式合并。
**`lib/tools/patch.py`**：排序过滤、`is_applied`、冲突 `FATAL`；已验证 `git -C <子目录> apply` 语义。

### 5.8 执行器：`lib/executor.py`

```python
def execute_steps(steps, ctx) -> BuildResult
def execute(buildable, ctx, target_name: str | None = None) -> int
def callBuildTarget(buildable, target_name: str | None = None, *,
                    argv: list[str] | None = None) -> int
def main(buildable, argv=None) -> int   # 兼容别名
```

- `execute()` 选择目标：显式 `target_name` > 默认最后一个目标；未知目标打印 `failed:` 并返回 3。
- `callBuildTarget()` 提供 `--target/-t`，`choices` 为全部目标名，默认最后一个目标。
- scope：解析绝对路径 → 实跑 `makedirs` → `ctx.scoped()`。
- children：递归；叶子 `RECOVERABLE` 重试至多 `ctx.retries` 次。
- dry-run 用 `getBuildPlan()` 递归打印目标层级，再打印各目标下的步骤；不建目录、不跑子进程；退出码 0/1/2/3。
- 头部汇总目标/步骤数量，`build dir` 只打印一次；步骤的 `cwd:` 仅在 scope 改变时显示，路径优先相对当前目录。
- 使用 `├─`/`└─` 连接线；空目标标注 `(no enabled steps)`。
- 颜色仅在 TTY 启用，遵守 `NO_COLOR` 与 `TERM=dumb`。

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
- 本地包 Step 进入后断言 `getBuildDir()` 等于预期目录，不符 `FATAL`。

### 5.9 示例 recipe

**`examples/x86_64_generic.py`**

```python
from lib.executor import callBuildTarget
from lib.openwrt import Feed, OpenWrt, OpenWrtPackage
from lib.package import PackageSourceCode

OPENWRT_REV = "a25fb079b1463cd5d7d69c6d9a1c28d873291ebb"

firmware = OpenWrt(
    src=PackageSourceCode().fetchFromGithub(
        owner="openwrt", repo="openwrt", dest="openwrt", rev=OPENWRT_REV),
    target="x86",
    subtarget="64",
    profile="Generic",
    feeds=(
        Feed("packages", "https://git.openwrt.org/feed/packages.git"),  # 未被引用也更新
        Feed("luci", "https://git.openwrt.org/project/luci.git"),
        # Feed("luci", "https://git.openwrt.org/project/luci.git", commit="<40-hex>"),
    ),
    packages=(
        OpenWrtPackage("dropbear"),
        OpenWrtPackage.from_feed("luci", ["luci", "luci-ssl"]),
        OpenWrtPackage("hello", path="examples/packages/hello"),
        # OpenWrtPackage("dropbear", path="examples/packages/dropbear", override=True),
        # OpenWrtPackage.from_feed("luci", ["luci", "luci-ssl"], override=True),
    ),
)

if __name__ == "__main__":
    raise SystemExit(callBuildTarget(firmware))
```

- `packages` feed 未被任何包引用，但仍会被 `feeds update -a` 更新。
- 同一 feed 的 `luci`/`luci-ssl` 用 `from_feed` 一次声明，执行时仍是一次 `feeds install -p luci ...`。
- `hello` 验证普通本地包落位。
- 注释中的 `dropbear` 本地包演示 override：走 `src-link` 本地 feed，最终来源 `package/feeds/openwrt_local/dropbear/`。

### 5.10 仓库卫生与文档

`.gitignore`：`__pycache__/`、`*.py[cod]`、`.build/`、`openwrt/`、`.venv/`、`*.log`、`.DS_Store`。

README 覆盖：

- 三类包；普通本地包 vs override 本地包的落位差异。
- 多 feed 声明、`feeds.conf` 生成、全量 update、commit 固定。
- 批量 install API 与示例。
- 重名/override 的限制（源目录 basename）。
- Ubuntu 前置、dry-run、`.packageinfo` 查看、清理 `.build/`。
- 已知限制与后续阶段。

---

## 6. 公开 API 与兼容性

| 旧 API | 新 API |
| --- | --- |
| `Package(src)` | `Package(name, src=None, *, depends)`（无 `description`） |
| `OpenWrt(src, packages)` | `OpenWrt(src, *, target, subtarget, profile, config=None, extraConfig="", feeds, packages)` |
| — | `Feed(name, url, *, commit="", type="src-git")` |
| — | `Feed.local(name, path) -> Feed`（`src-link`） |
| — | `OpenWrtPackage.from_feed(feed, names: list[str], override=False) -> FeedPackages` |
| — | `OpenWrtPackage(name, src=None, *, feed=None, path=None, override=False, config="")` |
| — | `Feeds.install(feed, packages, *, override=False)` |
| `packages=[Package | str]` | `packages=[OpenWrtPackage | FeedPackages | str]` |
| `fetchFromGithub(owner, dest, repo, rev)` | `fetchFromGithub(owner, repo, dest="", *, rev)` |
| `getActions() -> list[Callable]` | `getActions() -> list[Step]`（兼容别名） |
| — | `BuildTarget(target_name, target_steps)` |
| — | `ConditionalSteps(steps, *, when)` |
| — | `@build_step("名称")` |
| — | `Package.getBuildTarget(name) -> BuildTarget` |
| — | `Package.getBuildPlan(names) -> list[BuildPlanTarget | BuildPlanStep]` |
| — | `lib/openwrt/config.py`: `prepare_seed_config`、`write_generated_config`、`make_defconfig`、`validate_config`、`diff_config` |
| — | `Package.getSteps(names: list[str]) -> list[Step]` |
| `BuildCtx(未实现)` | `BuildCtx(workspace=".build", *, build_dir=None, dry_run=False, retries=3)` |
| `Package.fetch(ctx, retries)` | `lib.executor.callBuildTarget(buildable, target_name=None, *, argv=None)` |

根目录 `openwrt.py` 删除，模块移入 `lib/openwrt/`；`airpi.py` 删除（迁入 `examples/`）。

---

## 7. 失败模式与幂等

| 场景 | 分类 | 行为 |
| --- | --- | --- |
| 缺 git / 下载器 / make / perl | `FATAL` | 退出 3，提示安装 |
| clone/fetch 网络失败 | `RECOVERABLE` | 重试 ≤3 次 |
| feed commit 与声明不符 | `FATAL` | 打印 HEAD 与期望 commit |
| `src-link` 路径含空白 | `ValueError` | 声明期失败（feeds.conf 限制） |
| feed 名与 `openwrt_local` 冲突 | `ValueError` | 保留名 |
| feed 包不在 feed 索引中 | `FATAL` | 提示包名/feed 名 |
| feed 包来源不是声明 feed | `FATAL` | 打印实际 Source-Makefile |
| 普通本地包目标被跟踪 | `FATAL` | 核心包路径冲突 |
| `.packageinfo` 重名 | `FATAL` | 列出所有来源；override 需靠 feed 覆盖机制 |
| override 后仍重名（basename 不一致） | `FATAL` | 提示把本地包目录命名为核心源目录名 |
| 本地包未出现在 `.packageinfo` | `FATAL` | Makefile 未定义该包名 |
| `prepare-tmpinfo` 失败 | `FATAL` | 输出末尾错误 |
| dry-run | — | 零写入、零子进程 |

幂等：

- 源码 fetch 强制回锁定 commit；
- `feeds update -a` 幂等；固定 commit 的 feed 不拉取；
- `src-link` 每次重建 symlink/索引；
- `feeds install -f` 幂等（已有 symlink 时脚本跳过或重建）；
- 普通本地包覆盖式更新；补丁已应用跳过；
- `feeds.conf` 每次按声明重写。

---

## 8. 测试计划（stdlib unittest，无网络）

| 测试文件 | 覆盖点 |
| --- | --- |
| `test_build.py` | `BuildCtx` scoped、`Step` scope/children、结果码；`BuildTarget`、`ConditionalSteps`、`build_step` |
| `test_package.py` | `dest=""`、校验、动作顺序、无 `description`；`fetchUrl` 单文件下载/文件名覆盖/不解压；`fetchFromZip` 下载+解压；目标组合、条件求值、`getBuildPlan` 层级 |
| `test_openwrt_package.py` | 四形态互斥；`override` 合法性；`config=` 保存/类型；`from_feed` 展开与组内重名；`is_local_override`/`expected_source`；resolve 分类；虚拟包 `config_name` |
| `test_feeds.py` | `Feed.conf_line`/commit 校验；`write_conf`（多 feed + `src-link`）；`update -a`；`install(feed, [..])` 单命令与 `-f`；虚拟包/缺失包聚合预检；`available`/`verify_commits`；索引解析、`Provides:` 与重名 |
| `test_openwrt.py` | 四个目标与条件步骤；dry-run 目标层级；config 源类型/非空校验、staging scope、seed 步骤；配置 target 步骤顺序；`packages` 展开 `FeedPackages`；同一 feed 只触发一次 install；安装预检聚合；具体 provider 生成配置；普通/override 本地包 scope；`validate_packages` 虚拟包 |
| `test_openwrt_config.py` | seed 重命名/多文件/空文件；生成 target/package/package-config；extraConfig；make defconfig；.config 校验；diff 输出 |
| `test_executor.py` | scope、children、重试、dry-run、默认/显式目标、`--target`、退出码 |
| `test_examples.py` | 加载 recipe、`buildtarget`、导入无副作用 |
| `test_tools_*` | git（本地 bare 仓库）、download、copy、patch、archive 解压；不联网 |

- 网络/真实 `prepare-tmpinfo` 测试由 `OPENWRT_BUILD_NETWORK_TEST=1` 开启，默认跳过。
- `src-link` 集成测试：临时 workspace + 一个本地包目录，断言 `feeds.conf` 行、`feeds install -f` 命令、最终期望来源。

---

## 9. 实施顺序

1. 仓库卫生：`.gitignore`、包 `__init__.py`。
2. `lib/build.py`：`Step`、`BuildCtx`、`BuildResult`。
3. `lib/tools/*` + 单测。
4. `lib/package.py`：`dest=""`、移除 `description`。
5. `lib/openwrt/package.py`：`OpenWrtPackage`、`override`、expected source。
6. `lib/openwrt/feeds.py`：`Feed`、`Feeds`、`write_conf`、`update -a`、`install`、索引、commit 校验。
7. `lib/openwrt/target.py`：动作编排、本地 feed 落位、`prepare-tmpinfo`、校验。
8. `BuildTarget`/`ConditionalSteps`/`@build_step`；`Package.getBuildTarget`/`getSteps`。
9. `OpenWrt.buildtarget` 与条件方法；步骤工厂按名称注册。
10. config 源：`PackageSourceCode.fetchUrl`、`OpenWrt.config`、staging 与 seed 重命名。
11. `lib/openwrt/config.py`：`.config` 生成、`make defconfig`、校验、diff。
12. `OpenWrtPackage.config`、`OpenWrt.extraConfig` 与配置 target 步骤。
13. `lib/executor.py`：`callBuildTarget`、`--target`。
14. `examples/*` + `examples/packages/hello`。
15. `README.md`。
16. 测试、dry-run 与提交。

---

## 10. 验收步骤

```bash
# 本机（macOS，仅开发验证）
python3 -m unittest discover -s tests -v
python3 examples/x86_64_generic.py --dry-run
python3 examples/x86_64_generic.py --dry-run --target 准备源码
python3 examples/x86_64_generic.py --dry-run --target 配置
git status --short

# 配置产物
test -f .build/src/openwrt/.config
grep -q '^CONFIG_TARGET_x86_64_DEVICE_generic=y$' .build/src/openwrt/.config
grep -q '^CONFIG_PACKAGE_dropbear=y$' .build/src/openwrt/.config
test -s .build/config.diff

# Linux 构建机
python3 examples/x86_64_generic.py
git -C .build/src/openwrt rev-parse HEAD
cat .build/src/openwrt/feeds.conf                          # 含 packages、luci
test -d .build/src/openwrt/feeds/packages                  # 未引用的 feed 也更新了
test -f .build/src/openwrt/package/hello/Makefile
grep -q '^Package: luci$' .build/src/openwrt/tmp/.packageinfo
grep -q 'Source-Makefile: package/feeds/luci/.*/luci/Makefile' .build/src/openwrt/tmp/.packageinfo
python3 examples/x86_64_generic.py                         # 幂等

# override（取消注释 dropbear 本地包示例后）
grep -q 'Source-Makefile: package/feeds/openwrt_local/dropbear/Makefile' \
  .build/src/openwrt/tmp/.packageinfo
```

---

## 11. 假设与开放问题

### 11.1 已确认假设

- 构建机为 Ubuntu 24.04 x86_64，Python ≥3.10，装有 git、GNU make ≥4、perl 与下载器，可出网；macOS 上用 `gmake`。
- 本期做源码/feeds/包准备和配置阶段（`.config`、`make defconfig`、校验、diff），不编译；generic x86_64 是测试目标。
- 多 feed 全部 update（含未引用）；安装只针对声明的包；同一 feed 多包一次命令。
- 自定义 feed 由 recipe 声明并生成 `feeds.conf`；commit 用 `^<sha>` 固定并二次校验。
- 普通本地包在 `package/<name>`；override 本地包走 `src-link` 本地 feed，不删除核心源。
- 任何重名默认 `FATAL`；只有 `override=True` 才通过 `feeds install -f` + `scan.awk` 覆盖。
- config 源是 `PackageSourceCode`；动作在 `<workspace>/config` 执行；单文件或 `defconfig`/`.config` 自动重命名为 `<openwrt>/.config`，recipe 无需 `filename`。
- `OpenWrtPackage.config` 与 `OpenWrt.extraConfig` 原文追加；`.packageinfo` 的 `Config:` 由 `prepare-tmpinfo`/`make defconfig` 处理。
- `fetchFromZip` 按扩展名解压 `.zip`/`.tar`/`.tar.gz`/`.tar.xz` 到 `dest`，保留归档内相对路径，不保留压缩包；绝对路径、`..`、越界链接和设备文件视为 `FATAL`。
- `buildtarget` 统一为 `list[BuildTarget]`，默认目标为最后一个；`ConditionalSteps` 合并同条件、连续的步骤，条件方法返回 `bool`。

### 11.2 待在评审中确认

1. **本地 override 的暂存目录**：当前在 `<workspace>/local-feeds/<name>`；是否需要放到 OpenWrt 树内（例如 `local-feeds/`）以便随树一起清理。
2. **`src-link` 路径含空白**：当前直接拒绝；是否需要支持（feeds.conf 本身不支持引号）。
3. **未引用 feed 是否也要 `feeds install` 其索引**：当前 update 全部，但只 install 声明的包。
4. **本地 override 源目录 basename 必须等于核心源目录名**：这是 `scan.awk` 的限制；是否接受，或在校验失败时给出更强的自动改名建议。
5. **`path` 的定位基准**：当前按声明时 cwd 解析；是否改为相对 recipe 文件目录。
6. **`src` 包与 feed 包互斥**：是否允许“feed 包 + 本地补丁”。
7. **根目录 `airpi.py` 的去留**：计划迁入 `examples/` 并删除根文件。
8. **锁定版本**：x86 示例用 `a25fb07…`，AP3000M 用 `19a15f9…`；是否统一。
9. **压缩包顶层目录是否剥离**：当前保留归档内路径（例如 GitHub zip 会得到 `<repo>-main/`）；是否需要 `strip_components`。
10. **并发与锁**：是否需要文件锁防止同一 `.build/` 被两个进程同时写。
11. **`from_feed` 的返回形态**：当前返回 `FeedPackages` 组对象，作为一个元素放入 `packages`；是否更希望返回可展开的 tuple（recipe 里写 `*OpenWrtPackage.from_feed(...)`）。

---

## 12. 后续阶段（本期之外）

1. Build 阶段：`make -j$(nproc)`。
2. Image 阶段：产物收集、校验和、命名。
3. 发布：CI 或构建机脚本化，AP3000M 资产接入。

扩展方式：新增阶段作为新的 `Step` 列表挂在 `OpenWrt` 上，由 executor 统一重试、scope 与日志。

---

## 13. 风险与对策

| 风险 | 影响 | 对策 |
| --- | --- | --- |
| 全量 `feeds update -a` 慢 | 首次时间长 | 日志提示；后续增量；固定 commit 的 feed 不拉取 |
| `prepare-tmpinfo` 首次慢（host prereq） | 首次时间长 | 日志提示；超时设足 |
| `src-link` 本地 feed 名冲突 | 生成配置失败 | `openwrt_local` 保留名 + 声明期校验 |
| override 依赖 basename | 多包核心源无法覆盖 | 校验重名并提示改名；不做破坏性删除 |
| feed commit 被上游改写/不可达 | 无法签出 | `FATAL`，提示改用可达 commit |
| `.packageinfo` 重名 | 构建歧义 | `FATAL`；override 走 feed 覆盖机制 |
| 本地包让树变脏 | `git status` 未跟踪文件 | 预期行为；不使用 `git clean` 误删 |
| 本机代理/网络不稳 | macOS 无法完整验收 | 优先 `gmake`；完整流程放 Linux |

---

## 14. 修订记录

| 日期 | 修改人 | 内容 |
| --- | --- | --- |
| 2026-10-23 | 接手方 | 初稿 |
| 2026-10-23 | 接手方 | 引入 `OpenWrtPackage`；核心/feed 仅做存在性校验 |
| 2026-10-23 | 接手方 | `OpenWrtPackage` 继承 `Package`、`src` 可选；本地包 build_dir 为 `package/<name>` |
| 2026-10-23 | 接手方 | 移除 `description`；模块迁入 `lib/openwrt/`；实现 `feeds.py`；以 `.packageinfo` 为唯一索引；重名 `FATAL` |
| 2026-10-23 | 接手方 | recipe 声明 `Feed` 并生成 `feeds.conf`；commit 固定并校验；feed 来源严格匹配；新增 `override` |
| 2026-10-23 | 接手方 | 按反馈：多 feed 全量 update；`Feeds.install(feed, packages)` 批量安装；本地 override 改用 `src-link` 本地 feed + `feeds install -f`，取消删除核心目录 |
| 2026-10-23 | 接手方 | 新增 recipe 侧 `OpenWrtPackage.from_feed(feed, *names, override=False) -> FeedPackages`，在 `packages` 参数中一次声明同一 feed 的多个包；执行时按 `(feed, override)` 合并为一次 install |
| 2026-10-23 | 接手方 | 按计划实施：`lib/openwrt/` 模块、`Feeds`/`Feed`/包校验、`src-link` 本地 override、示例与 97 个单测；本地 feed 名使用 `openwrt_local`，匹配 `scripts/feeds` 的 `\w+` feed 名约束 |
| 2026-10-23 | 接手方 | 按反馈：`from_feed`/`FeedPackages` 的 `names` 由可变参数改为 `list[str]`，`FeedPackages.names` 保存列表 |
| 2026-10-23 | 接手方 | 新增 `Feed.local(name, path)`：把本地目录作为 `src-link` feed 导入；`prepare_tmpinfo` 优先使用 `gmake`；本地 feed 示例 `myfeed`/`hello2` 已端到端验证 |
| 2026-10-24 | 接手方 | 新增 `PackageSourceCode.fetchUrl`（只下载文件，支持 `filename`/`sha256`）与 `OpenWrt.config`；`prepare config` 在 OpenWrt 根目录执行；修复 x86 示例的 `from_feed`/路径引用 |
| 2026-10-24 | 接手方 | 补全 `fetchFromZip`：按扩展名解压 `.zip`/`.tar`/`.tar.gz`/`.tar.xz` 到 `dest`，新增 `lib/tools/archive.py`（路径/链接安全检查），压缩包不保留 |
| 2026-10-24 | 接手方 | `getActions` 重构：新增 `BuildTarget`/`ConditionalSteps`/`@build_step`；`Package` 支持 `getBuildTarget`/`getSteps`；OpenWrt 声明“准备源码/更新安装Feeds/配置/编译”；executor 增加 `callBuildTarget` 与 `--target` |
| 2026-10-24 | 接手方 | dry-run 改为基于 `getBuildPlan` 输出目标层级（`target 编译 → target 配置 → ...`），执行步骤仍由同一计划扁平化得到 |
| 2026-10-24 | 接手方 | dry-run 渲染改为树形：`├─`/`└─`、目标/步骤名分层、相对 `cwd:`、头部目标计数；TTY 下自动着色 |
| 2026-10-24 | 接手方 | 实现配置阶段：config 源在 `<workspace>/config` 暂存并自动选择单文件/`defconfig`/`.config` 重命名为 `.config`；生成 target/profile/package 配置、package `config=` 与 `extraConfig`；`make defconfig`、校验与 `config.diff` |
| 2026-10-24 | 接手方 | 提取 `config.py`/`feeds.py` 重复的 make 调用与进程执行逻辑到 `lib/tools/make.py`（`find_make`、`run_make`、`run_command`、`command_error_detail`、`gnu_make_env`），行为与超时不变 |
| 2026-10-24 | 接手方 | 按反馈：所有外部命令执行、超时/缺失程序处理、错误文案与 PATH 查找统一到 `lib/tools/run.py`（`run`、`failure_reason`、`error_detail`、`find_program`、`missing_result`）；git/download/make 不再直接调用 `subprocess` |
| 2026-10-24 | 接手方 | 新增 `lib/arguments.py` 的单方法 `ArgumentValidator`（类型原型作为参数，配合 `optional`/`non_empty`/`choices`/`pattern`/`item`/`unique`/`directory`），替换 `build`、`package`、`openwrt` 模块中重复的参数检查 |
| 2026-10-24 | 接手方 | feeds 支持 `branch=`：写出 `url;branch`；update 前切换已有 checkout 并设置 upstream，update 后校验分支；新增 `git.switch_branch`/`current_branch` |
| 2026-10-24 | 接手方 | 按反馈：`fetch_repo` 遇到非 git 目标或 origin 不匹配时默认删除旧目录并用警告保留原提示，不再 `FATAL`；空目录仍静默清理 |
