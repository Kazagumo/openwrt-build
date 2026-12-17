"""Build honk-core locally and prepare kenzok8/openwrt-honk for OpenWrt.

The upstream tree is always fetched at its default-branch HEAD; no commit is
pinned here.  Cross-compilation uses the pinned OpenWrt SDK for the firmware's
own target (mediatek/filogic: gcc 14.3.0 + musl 1.2.5), so honk-core is built
with the same C library the device runs.  Upstream builds inside an Alpine
container; this recipe needs neither a container runtime nor Zig.

``honk.py`` is a preparation recipe, not an OpenWrt firmware recipe:

1. fetch ``kenzok8/openwrt-honk`` (first) and ``daeuniverse/honk``;
2. download and verify the OpenWrt SDK, and install the pinned Rust
   toolchains plus the prebuilt ``bpf-linker``;
3. build and verify the eBPF object and stamp its toolchain;
4. cross-compile ``honk-core`` for the target arch with the SDK toolchain;
5. copy the binary and LICENSE into ``openwrt-honk/honk/files/``;
6. replace the fetched ``honk/Makefile`` with the local Makefile that installs
   from ``files/`` instead of downloading a Release asset;
7. optionally copy the prepared ``openwrt-honk`` tree into ``HONK_output``.

Prerequisites (Linux x86_64 build host): Rust/rustup, Cargo, Clang/LLVM for
bindgen, CMake, pkg-config, binutils/readelf, zstd, tar, a host C/C++ toolchain
and network access to GitHub, crates.io and downloads.openwrt.org.  The SDK
and bpf-linker are downloaded and checksum-verified automatically.
"""

from __future__ import annotations

import glob
import logging
import os
import platform
import re
import shutil
import sys
from typing import Optional

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from lib.build import (
    BUILD_SUCCESS,
    BuildResult,
    BuildTarget,
    ConditionalSteps,
    Step,
    build_step,
)
from lib.executor import callBuildTarget
from lib.package import Package, PackageSourceCode
from lib.tools import run as run_tools
from lib.tools.archive import extract_archive
from lib.tools.download import download_file

log = logging.getLogger("openwrt-build")


def read_toolchain_channel(path: str) -> str:
    """Read ``channel = "..."`` from a ``rust-toolchain.toml`` file."""
    with open(path, "r", encoding="utf-8") as handle:
        content = handle.read()
    match = re.search(r'^\s*channel\s*=\s*"([^"]+)"', content, re.MULTILINE)
    if match is None:
        raise ValueError(f"{path} has no toolchain channel")
    return match.group(1)


def host_bpf_linker_asset() -> str:
    """Return the bpf-linker release asset triple for the build host."""
    system = platform.system()
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        arch = "x86_64"
    elif machine in ("aarch64", "arm64"):
        arch = "aarch64"
    else:
        raise ValueError(
            "bpf-linker has no prebuilt release for this host "
            f"architecture: {platform.machine()!r}"
        )

    if system == "Linux":
        return f"{arch}-unknown-linux-musl"
    if system == "Darwin":
        return f"{arch}-apple-darwin"
    raise ValueError(
        "bpf-linker prebuilt releases are supported only for Linux "
        f"and macOS hosts, not {system!r}"
    )


class HonkBuilder(Package):
    """Prepare a locally built honk package on top of openwrt-honk."""

    # -- configuration -------------------------------------------------
    # Defaults; every value can be overridden through HonkBuilder(...).

    HONK_FEATURES = "clash-api,ebpf,rprx,native-api,jemalloc"

    # Cross C/C++ toolchain: the official OpenWrt SDK for the firmware's own
    # target.  It gives us the exact gcc/musl pair the device runs, so no
    # container and no Zig are involved.  The SDK is published per target;
    # bumping the version means bumping all three constants together.
    SDK_VERSION = "25.12.4"
    SDK_TARGET = "mediatek/filogic"
    SDK_ARCHIVE = (
        "openwrt-sdk-25.12.4-mediatek-filogic_gcc-14.3.0_musl.Linux-x86_64"
        ".tar.zst"
    )
    SDK_URL = (
        "https://downloads.openwrt.org/releases/25.12.4/targets/"
        "mediatek/filogic/"
        "openwrt-sdk-25.12.4-mediatek-filogic_gcc-14.3.0_musl.Linux-x86_64"
        ".tar.zst"
    )
    SDK_SHA256 = (
        "411a2277ca10f909c30275a506aab4dc28a4f1281d7fda4f19faaa2ded6630bb"
    )
    # Toolchain layout inside the SDK; discovered at runtime because the
    # suffix carries gcc and libc versions.
    SDK_TOOLCHAIN_GLOB = "staging_dir/toolchain-aarch64_cortex-a53_*"
    SDK_SYSROOT_GLOB = "staging_dir/target-aarch64_cortex-a53_*"
    SDK_SYSROOT_DIR = "staging_dir/target-aarch64_cortex-a53_musl"

    # OpenWrt/honk-core architecture mapping.  Only aarch64 is built: the
    # Airpi AP3000M firmware is the consumer, and each extra architecture
    # would need its own SDK download.
    ARCH_TARGETS: dict[str, dict[str, str]] = {
        "aarch64": {
            "rust": "aarch64-unknown-linux-musl",
            "file_marker": "ARM aarch64",
            "sdk_prefix": "aarch64-openwrt-linux-musl",
        },
    }

    REQUIRED_TOOLS = (
        "git",
        "rustup",
        "cargo",
        "readelf",
        "file",
        "zstd",
        "tar",
        "cmake",
        "pkg-config",
        "cc",
        "c++",
    )

    BUILD_TIMEOUT = 3600
    QUERY_TIMEOUT = 120

    def __init__(
        self,
        arch: str,
        output: Optional[str] = None,
        *,
        src: Optional[PackageSourceCode] = None,
        openwrt_honk_dir: str,
        honk_src_dir: str,
        features: str = HONK_FEATURES,
        arch_targets: Optional[dict[str, dict[str, str]]] = None,
        required_tools: tuple[str, ...] = REQUIRED_TOOLS,
        build_timeout: int = BUILD_TIMEOUT,
        query_timeout: int = QUERY_TIMEOUT,
    ) -> None:
        """Create the honk preparation recipe.

        ``src`` may be a ready ``PackageSourceCode``; when omitted, one is
        built from the repository, directory and revision options below.
        Every class-level default can be overridden here: source repositories,
        directory names, features, tool list, architecture map and timeouts.
        ``output`` is an optional parent directory; when set, the finished
        ``openwrt-honk`` tree is copied to ``<output>/openwrt-honk`` after
        the Makefile has been replaced.
        """
        targets = (
            dict(self.ARCH_TARGETS)
            if arch_targets is None
            else dict(arch_targets)
        )
        if arch not in targets:
            available = ", ".join(sorted(targets))
            raise ValueError(
                f"unsupported honk target architecture {arch!r}; "
                f"available: {available}"
            )
        if output is not None:
            if not isinstance(output, str):
                raise TypeError("output must be a string or None")
            output = output.strip() or None
        if src is not None and not isinstance(src, PackageSourceCode):
            raise TypeError("src must be a PackageSourceCode")

        self.arch = arch
        self.output = output
        self.openwrt_honk_dir = openwrt_honk_dir
        self.honk_src_dir = honk_src_dir
        self.features = features
        # Environment entries contributed by preparation steps (for example
        # HONK_DOONA_DIR from 安装Doona UI).  _build_core merges them as is.
        self._env: dict[str, str] = {}
        self.arch_targets = targets
        self.required_tools = tuple(required_tools)
        self.build_timeout = build_timeout
        self.query_timeout = query_timeout
        self.jobs = os.cpu_count() or 1

        super().__init__("honk", src)

        self.buildtarget = [
            BuildTarget("准备源码", ["获取源码"]),
            BuildTarget(
                "安装工具链",
                [
                    "检查构建环境",
                    "安装SDK工具链",
                    "安装Rust工具链",
                    "安装bpf-linker",
                    ConditionalSteps(
                        when=self.needs_doona,
                        steps=["安装Doona UI"],
                    ),
                ],
            ),
            BuildTarget(
                "编译",
                [
                    "准备源码",
                    "安装工具链",
                    "编译eBPF",
                    "校验BTF",
                    "编译honk-core",
                ],
            ),
            BuildTarget(
                "更新openwrt-honk",
                [
                    "编译",
                    "校验honk-core架构",
                    "复制honk-core",
                    "复制LICENSE",
                    "替换honk-Makefile",
                    ConditionalSteps(
                        when=self.has_output,
                        steps=["复制openwrt-honk"],
                    ),
                ],
            ),
        ]

    def has_output(self) -> bool:
        return self.output is not None

    def needs_doona(self) -> bool:
        """True when the feature set embeds the doona dashboard."""
        return "native-ui" in {
            part.strip() for part in self.features.split(",") if part.strip()
        }

    # -- helpers -------------------------------------------------------
    @staticmethod
    def _read_text(path: str) -> str:
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read()

    @staticmethod
    def _read_channel(path: str) -> str:
        """Read ``channel = "..."`` from a rust-toolchain.toml file."""
        return read_toolchain_channel(path)

    @staticmethod
    def _read_env_file(path: str) -> dict[str, str]:
        """Read a simple KEY=VALUE pins file without executing shell code."""
        values: dict[str, str] = {}
        for raw in HonkBuilder._read_text(path).splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :].strip()
            key, separator, value = line.partition("=")
            if not separator:
                continue
            key = key.strip()
            value = value.strip()
            if (
                len(value) >= 2
                and value[0] == value[-1]
                and value[0] in "'\""
            ):
                value = value[1:-1]
            if key:
                values[key] = value
        return values

    @staticmethod
    def _clean_rust_env() -> dict[str, str]:
        """Return the environment with caller Rust flags removed."""
        env = os.environ.copy()
        env.pop("RUSTFLAGS", None)
        env.pop("CARGO_ENCODED_RUSTFLAGS", None)
        return env

    def _run_command(
        self,
        description: str,
        args: list[str],
        *,
        cwd: str,
        env: Optional[dict[str, str]] = None,
        timeout: Optional[int] = None,
        max_output: Optional[int] = None,
        log_path: Optional[str] = None,
    ) -> BuildResult:
        if timeout is None:
            timeout = self.build_timeout
        proc = run_tools.run(
            args,
            cwd=cwd,
            env=env,
            timeout=timeout,
            operation=description,
        )
        if proc.returncode != 0:
            detail = run_tools.error_detail(
                proc,
                description,
                program=args[0],
                max_output=(
                    max_output
                    if max_output is not None
                    else run_tools.DEFAULT_MAX_OUTPUT
                ),
            )
            if log_path:
                detail += self._write_build_log(
                    log_path, args, proc
                )
            return BuildResult.fatal(detail)
        return BuildResult.success()

    @staticmethod
    def _write_build_log(
        log_path: str, args: list[str], proc
    ) -> str:
        """Persist a failing command's full output; return a note for it."""
        try:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            with open(log_path, "w", encoding="utf-8") as handle:
                handle.write(f"$ {' '.join(args)}\n")
                handle.write(proc.stdout or "")
                handle.write(proc.stderr or "")
        except OSError as exc:
            return f" (cannot write build log: {exc})"
        return f" (full output: {log_path})"

    @property
    def _target(self) -> dict[str, str]:
        return self.arch_targets[self.arch]

    @property
    def _rust_target(self) -> str:
        return self._target["rust"]

    def _openwrt_honk_root(self, ctx) -> str:
        return os.path.join(ctx.getBuildDir(), self.openwrt_honk_dir)

    def _honk_src_root(self, ctx) -> str:
        return os.path.join(ctx.getBuildDir(), self.honk_src_dir)

    def _binary_path(self, ctx) -> str:
        return os.path.join(
            self._honk_src_root(ctx),
            "target",
            self._rust_target,
            "release",
            "honk-core",
        )

    def _openwrt_honk_files(self, ctx) -> str:
        return os.path.join(
            self._openwrt_honk_root(ctx), "honk", "files"
        )

    def _tools_root(self, ctx) -> str:
        return os.path.join(ctx.getWorkspace(), "tools")

    def _bpf_linker_bin(self, ctx) -> str:
        return os.path.join(self._tools_root(ctx), "bin")

    def _doona_dir(self, ctx) -> str:
        """Directory the ``native-ui`` feature embeds doona from."""
        return os.path.join(self._tools_root(ctx), "doona")

    def _sdk_root(self, ctx) -> str:
        """Directory the SDK archive was extracted into."""
        return os.path.join(
            self._tools_root(ctx), f"sdk-{self.SDK_VERSION}"
        )

    def _sdk_toolchain_dir(self, ctx) -> str:
        """The SDK's aarch64 toolchain directory, or ``""`` when absent.

        Discovered with a glob because the directory name carries the SDK's
        gcc and libc versions (``toolchain-aarch64_cortex-a53_gcc-14.3.0_musl``).
        """
        pattern = os.path.join(self._sdk_root(ctx), self.SDK_TOOLCHAIN_GLOB)
        candidates = sorted(glob.glob(pattern))
        if len(candidates) != 1:
            return ""
        return candidates[0]

    def _with_tool_path(
        self, ctx, env: dict[str, str]
    ) -> dict[str, str]:
        current = env.get("PATH", "")
        toolchain_bin = ""
        toolchain_dir = self._sdk_toolchain_dir(ctx)
        if toolchain_dir:
            toolchain_bin = os.path.join(toolchain_dir, "bin")
        env["PATH"] = os.pathsep.join(
            part
            for part in (
                self._bpf_linker_bin(ctx),
                toolchain_bin,
                current,
            )
            if part
        )
        return env

    def _cargo_env(self, ctx) -> dict[str, str]:
        env = self._with_tool_path(ctx, self._clean_rust_env())
        # Nested cargo invocations from build.rs inherit this value too.
        env["CARGO_BUILD_JOBS"] = str(self.jobs)
        return env

    @staticmethod
    def _host_bpf_linker_asset() -> str:
        """Return the release asset triple for the build host."""
        return host_bpf_linker_asset()

    @staticmethod
    def _scope(relative: str):
        return lambda ctx: relative

    # -- source --------------------------------------------------------
    @build_step("检查构建环境")
    def _check_environment_steps(self) -> list[Step]:
        return [Step("check host build tools", self._check_host_tools)]

    @build_step("安装SDK工具链")
    def _install_sdk_steps(self) -> list[Step]:
        return [Step("download and extract OpenWrt SDK", self._install_sdk)]

    @build_step("安装Rust工具链")
    def _install_toolchains_steps(self) -> list[Step]:
        return [
            Step(
                "install pinned Rust toolchains",
                self._install_toolchains,
                scope=self._scope(self.honk_src_dir),
            )
        ]

    @build_step("安装bpf-linker")
    def _install_bpf_linker_steps(self) -> list[Step]:
        return [
            Step(
                "download pinned bpf-linker",
                self._install_bpf_linker,
                scope=self._scope(self.honk_src_dir),
            )
        ]

    @build_step("安装Doona UI")
    def _install_doona_steps(self) -> list[Step]:
        return [
            Step(
                "download pinned doona releases",
                self._install_doona,
            )
        ]

    @build_step("编译eBPF")
    def _build_ebpf_steps(self) -> list[Step]:
        return [
            Step(
                "cargo build eBPF object",
                self._build_ebpf,
                scope=self._scope(
                    os.path.join(self.honk_src_dir, "crates", "honk-ebpf")
                ),
            )
        ]

    @build_step("校验BTF")
    def _check_btf_steps(self) -> list[Step]:
        return [
            Step(
                "readelf check .BTF",
                self._check_btf,
                scope=self._scope(self.honk_src_dir),
            )
        ]

    @build_step("编译honk-core")
    def _build_core_steps(self) -> list[Step]:
        return [
            Step(
                "cargo build honk-core",
                self._build_core,
                scope=self._scope(self.honk_src_dir),
            )
        ]

    @build_step("校验honk-core架构")
    def _check_arch_steps(self) -> list[Step]:
        return [Step("file check honk-core", self._check_binary_arch)]

    @build_step("复制honk-core")
    def _copy_binary_steps(self) -> list[Step]:
        return [Step("install honk-core into files", self._copy_binary)]

    @build_step("复制LICENSE")
    def _copy_license_steps(self) -> list[Step]:
        return [Step("install LICENSE into files", self._copy_license)]

    @build_step("替换honk-Makefile")
    def _replace_makefile_steps(self) -> list[Step]:
        return [Step("replace honk/Makefile", self._replace_makefile)]

    @build_step("复制openwrt-honk")
    def _copy_openwrt_honk_steps(self) -> list[Step]:
        return [Step("copy openwrt-honk tree", self._copy_openwrt_honk)]

    # -- actions -------------------------------------------------------
    def _check_host_tools(self, ctx) -> BuildResult:
        missing = [
            tool for tool in self.required_tools if shutil.which(tool) is None
        ]
        if missing:
            return BuildResult.fatal(
                "missing build tools: "
                + ", ".join(missing)
                + "; install the packages listed in "
                ".github/workflows/honk-core.yml. "
                "The OpenWrt SDK and bpf-linker are downloaded from their "
                "pinned releases; no system cross toolchain, Zig, cargo "
                "install, or host LLVM build is needed."
            )
        return BuildResult.success()

    def _install_sdk(self, ctx) -> BuildResult:
        """Download, verify and extract the pinned OpenWrt SDK."""
        sdk_root = self._sdk_root(ctx)
        existing = self._sdk_toolchain_dir(ctx)
        if existing:
            log.info(
                "OpenWrt SDK %s already extracted at %s",
                self.SDK_VERSION,
                sdk_root,
            )
            return self._check_sdk_tools(existing)

        tools = self._tools_root(ctx)
        try:
            os.makedirs(tools, exist_ok=True)
        except OSError as exc:
            return BuildResult.fatal(f"cannot create {tools}: {exc}")

        archive = os.path.join(tools, self.SDK_ARCHIVE)
        result = download_file(self.SDK_URL, archive, sha256=self.SDK_SHA256)
        if result.result != BUILD_SUCCESS:
            return result

        tar_path = os.path.join(tools, f"sdk-{self.SDK_VERSION}.tar")
        result = self._run_command(
            "zstd decompress OpenWrt SDK",
            ["zstd", "-d", "-f", archive, "-o", tar_path],
            cwd=tools,
            timeout=self.query_timeout,
        )
        if result.result != BUILD_SUCCESS:
            return result

        extract_dir = os.path.join(
            tools, f".sdk-extract-{self.SDK_VERSION}"
        )
        try:
            shutil.rmtree(extract_dir, ignore_errors=True)
            os.makedirs(extract_dir)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot prepare {extract_dir}: {exc}"
            )

        result = self._run_command(
            "extract OpenWrt SDK",
            ["tar", "-xf", tar_path, "-C", extract_dir],
            cwd=tools,
            timeout=self.build_timeout,
        )
        if result.result != BUILD_SUCCESS:
            return result

        try:
            entries = [
                os.path.join(extract_dir, name)
                for name in os.listdir(extract_dir)
                if os.path.isdir(os.path.join(extract_dir, name))
            ]
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot inspect {extract_dir}: {exc}"
            )
        if len(entries) != 1:
            return BuildResult.fatal(
                f"unexpected OpenWrt SDK layout in {archive}: "
                f"{len(entries)} top-level directories"
            )

        try:
            if os.path.isdir(sdk_root) and not os.path.islink(sdk_root):
                shutil.rmtree(sdk_root)
            elif os.path.lexists(sdk_root):
                os.unlink(sdk_root)
            shutil.move(entries[0], sdk_root)
            shutil.rmtree(extract_dir, ignore_errors=True)
            for leftover in (archive, tar_path):
                if os.path.lexists(leftover):
                    os.remove(leftover)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot install OpenWrt SDK into {sdk_root}: {exc}"
            )

        toolchain = self._sdk_toolchain_dir(ctx)
        if not toolchain:
            return BuildResult.fatal(
                "OpenWrt SDK has no aarch64 toolchain under "
                f"{os.path.join(sdk_root, 'staging_dir')}"
            )

        log.info("OpenWrt SDK %s -> %s", self.SDK_VERSION, sdk_root)
        return self._check_sdk_tools(toolchain)

    def _check_sdk_tools(self, toolchain: str) -> BuildResult:
        prefix = self._target["sdk_prefix"]
        bin_dir = os.path.join(toolchain, "bin")
        missing = [
            f"{prefix}-{name}"
            for name in ("gcc", "g++", "ar", "ranlib")
            if not os.path.isfile(os.path.join(bin_dir, f"{prefix}-{name}"))
        ]
        if missing:
            return BuildResult.fatal(
                "OpenWrt SDK toolchain is incomplete: missing "
                + ", ".join(missing)
            )
        return BuildResult.success()

    def _sdk_sysroot(self, ctx) -> str:
        """The SDK's target sysroot, or ``""`` when the SDK has none."""
        pattern = os.path.join(self._sdk_root(ctx), self.SDK_SYSROOT_GLOB)
        candidates = sorted(glob.glob(pattern))
        return candidates[0] if len(candidates) == 1 else ""

    def _sdk_tool(self, ctx, name: str) -> str:
        """Absolute path of a toolchain binary, e.g. ``gcc`` or ``g++``."""
        toolchain = self._sdk_toolchain_dir(ctx)
        if not toolchain:
            raise RuntimeError(
                "OpenWrt SDK toolchain is missing; "
                "run the 安装工具链 target first"
            )
        prefix = self._target["sdk_prefix"]
        path = os.path.join(toolchain, "bin", f"{prefix}-{name}")
        if not os.path.isfile(path):
            raise RuntimeError(f"OpenWrt SDK toolchain lacks {path}")
        return path

    def _write_cmake_toolchain(self, ctx) -> str:
        """Write the CMake toolchain file used by boring-sys.

        ``CMAKE_SYSTEM_NAME`` is what makes CMake report
        ``CMAKE_CROSSCOMPILING``; BoringSSL bundles Google Benchmark, whose
        regex-engine probe otherwise tries to *run* an aarch64 test binary on
        the x86_64 host and fails the configure step.
        """
        gcc = self._sdk_tool(ctx, "gcc")
        gxx = self._sdk_tool(ctx, "g++")
        ar = self._sdk_tool(ctx, "ar")
        ranlib = self._sdk_tool(ctx, "ranlib")
        processor = self._rust_target.split("-")[0]

        # No CMAKE_SYSROOT on purpose: the SDK's gcc already has the toolchain
        # directory as its builtin sysroot, and overriding it with the target
        # staging dir would hide musl's headers.
        lines = [
            "# Generated by honk/honk.py; do not edit.",
            "set(CMAKE_SYSTEM_NAME Linux)",
            f"set(CMAKE_SYSTEM_PROCESSOR {processor})",
            f'set(CMAKE_C_COMPILER "{gcc}")',
            f'set(CMAKE_CXX_COMPILER "{gxx}")',
            f'set(CMAKE_ASM_COMPILER "{gcc}")',
            f'set(CMAKE_AR "{ar}")',
            f'set(CMAKE_RANLIB "{ranlib}")',
        ]
        # The probes cannot run under cross compilation; answering them up
        # front also skips two try_compile round trips.
        lines += [
            'set(HAVE_STD_REGEX ON CACHE BOOL "" FORCE)',
            'set(HAVE_STEADY_CLOCK ON CACHE BOOL "" FORCE)',
            "",
        ]

        path = os.path.join(
            self._tools_root(ctx), "cmake-aarch64-openwrt-linux-musl.cmake"
        )
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("\n".join(lines))
        except OSError as exc:
            raise RuntimeError(
                f"cannot write CMake toolchain file {path}: {exc}"
            )
        return path

    def _sdk_env(self, ctx) -> dict[str, str]:
        """Cross-build environment for the OpenWrt SDK toolchain.

        The SDK ships gcc/g++ for ``aarch64-openwrt-linux-musl``; wiring them
        into ``cc``/``cmake``/rustc keeps BoringSSL, jemalloc and SQLite on the
        same libc (musl 1.2.5) as the firmware.  ``link-self-contained=no``
        stops rustc from linking its own bundled musl on top of the SDK's.
        """
        toolchain = self._sdk_toolchain_dir(ctx)
        if not toolchain:
            raise RuntimeError(
                "OpenWrt SDK toolchain is missing; "
                "run the 安装工具链 target first"
            )

        gcc = self._sdk_tool(ctx, "gcc")
        gxx = self._sdk_tool(ctx, "g++")
        ar = self._sdk_tool(ctx, "ar")
        ranlib = self._sdk_tool(ctx, "ranlib")

        include_args: list[str] = []
        sysroot = self._sdk_sysroot(ctx)
        directories = [
            os.path.join(toolchain, "include"),
            os.path.join(toolchain, "usr", "include"),
        ]
        if sysroot:
            directories.append(os.path.join(sysroot, "usr", "include"))
        for directory in directories:
            if os.path.isdir(directory):
                include_args.append(f"-isystem {directory}")

        target_key = self._rust_target.replace("-", "_")
        target_upper = target_key.upper()

        # The SDK's gcc specs inject
        # ``-idirafter %:getenv(STAGING_DIR /usr/include)`` and
        # ``-L %:getenv(STAGING_DIR /usr/lib)``.  With the variable unset gcc
        # warns and expands it to nothing, which corrupts the next argument
        # (e.g. the compile of BoringSSL's bcm.cc fails).
        sdk_root = self._sdk_root(ctx)
        staging_target = sysroot or os.path.join(
            sdk_root, self.SDK_SYSROOT_DIR
        )

        env = self._cargo_env(ctx)
        env.update(
            {
                "STAGING_DIR": staging_target,
                "STAGING_DIR_HOST": os.path.join(
                    sdk_root, "staging_dir", "host"
                ),
                f"CC_{target_key}": gcc,
                f"CXX_{target_key}": gxx,
                f"AR_{target_key}": ar,
                f"RANLIB_{target_key}": ranlib,
                f"CARGO_TARGET_{target_upper}_LINKER": gcc,
                f"CARGO_TARGET_{target_upper}_RUSTFLAGS": (
                    "-C target-feature=+crt-static "
                    "-C link-self-contained=no"
                ),
                "BINDGEN_EXTRA_CLANG_ARGS": " ".join(include_args),
                "CMAKE_TOOLCHAIN_FILE": self._write_cmake_toolchain(ctx),
            }
        )
        return env
    def _install_toolchains(self, ctx) -> BuildResult:
        root = ctx.getBuildDir()
        try:
            stable = self._read_channel(
                os.path.join(root, "rust-toolchain.toml")
            )
            nightly = self._read_channel(
                os.path.join(
                    root, "crates", "honk-ebpf", "rust-toolchain.toml"
                )
            )
        except (OSError, ValueError) as exc:
            return BuildResult.fatal(
                f"cannot read honk Rust toolchain pins: {exc}"
            )

        stable_install = [
            "rustup",
            "toolchain",
            "install",
            stable,
            "--profile",
            "minimal",
            "--component",
            "rustfmt",
            "--component",
            "clippy",
        ]
        result = self._run_command(
            "rustup toolchain install stable",
            stable_install,
            cwd=root,
        )
        if result.result != BUILD_SUCCESS:
            return result

        nightly_install = [
            "rustup",
            "toolchain",
            "install",
            nightly,
            "--profile",
            "minimal",
            "--component",
            "rust-src",
            "--component",
            "llvm-tools",
        ]
        result = self._run_command(
            "rustup toolchain install nightly",
            nightly_install,
            cwd=root,
        )
        if result.result != BUILD_SUCCESS:
            return result

        target_add = [
            "rustup",
            "target",
            "add",
            "--toolchain",
            stable,
            self._rust_target,
        ]
        return self._run_command(
            f"rustup target add {self._rust_target}",
            target_add,
            cwd=root,
        )

    def _install_bpf_linker(self, ctx) -> BuildResult:
        root = ctx.getBuildDir()
        pins_path = os.path.join(root, ".github", "ci", "pins.env")
        try:
            pins = self._read_env_file(pins_path)
        except OSError as exc:
            return BuildResult.fatal(f"cannot read {pins_path}: {exc}")

        version = pins.get("BPF_LINKER_VERSION", "")
        checksum = pins.get("BPF_LINKER_SHA256", "")
        if not version:
            return BuildResult.fatal(
                f"{pins_path} does not pin BPF_LINKER_VERSION"
            )
        if not checksum:
            return BuildResult.fatal(
                f"{pins_path} does not pin BPF_LINKER_SHA256"
            )

        try:
            host = self._host_bpf_linker_asset()
        except ValueError as exc:
            return BuildResult.fatal(str(exc))

        tag = version if version.startswith("v") else f"v{version}"
        asset = f"bpf-linker-{host}.tar.zst"
        url = (
            "https://github.com/aya-rs/bpf-linker/releases/download/"
            f"{tag}/{asset}"
        )

        tools = self._tools_root(ctx)
        bin_dir = self._bpf_linker_bin(ctx)
        archive = os.path.join(tools, asset)
        tar_path = os.path.join(tools, "bpf-linker.tar")
        try:
            os.makedirs(bin_dir, exist_ok=True)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot create bpf-linker directory {bin_dir}: {exc}"
            )

        # The upstream pins contain the checksum for the x86_64 Linux
        # release used by CI.  Other host assets (Linux aarch64, macOS) are
        # downloaded from the same pinned tag but have no pinned hash here.
        expected_hash = (
            checksum if host == "x86_64-unknown-linux-musl" else ""
        )
        if not expected_hash:
            log.warning(
                "no pinned bpf-linker checksum for %s; downloading %s "
                "without hash verification",
                host,
                asset,
            )

        result = download_file(url, archive, sha256=expected_hash)
        if result.result != BUILD_SUCCESS:
            return result

        result = self._run_command(
            "zstd decompress bpf-linker",
            ["zstd", "-d", "-f", archive, "-o", tar_path],
            cwd=tools,
            timeout=self.query_timeout,
        )
        if result.result != BUILD_SUCCESS:
            return result

        result = self._run_command(
            "extract bpf-linker",
            ["tar", "-xf", tar_path, "-C", bin_dir],
            cwd=tools,
            timeout=self.query_timeout,
        )
        if result.result != BUILD_SUCCESS:
            return result

        binary = os.path.join(bin_dir, "bpf-linker")
        if not os.path.isfile(binary):
            return BuildResult.fatal(
                f"bpf-linker archive did not contain {binary}"
            )
        try:
            os.chmod(binary, 0o755)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot make {binary} executable: {exc}"
            )

        log.info("bpf-linker %s -> %s", version, binary)
        return BuildResult.success()

    def _install_doona(self, ctx) -> BuildResult:
        """Fetch the doona dashboard pinned by the honk checkout.

        ``native-ui`` embeds both editions at build time: build.rs reads
        ``HONK_DOONA_DIR`` and its ``-lite`` sibling, so the releases are
        unpacked next to each other under the tools directory.
        """
        pins_path = os.path.join(
            self._honk_src_root(ctx), ".github", "ci", "pins.env"
        )
        try:
            pins = self._read_env_file(pins_path)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot read {pins_path}: {exc}; run 准备源码 first"
            )

        version = pins.get("DOONA_VERSION", "")
        if not version:
            return BuildResult.fatal(
                f"{pins_path} does not pin DOONA_VERSION"
            )
        checksums = {
            "doona": pins.get("DOONA_SHA256", ""),
            "doona-lite": pins.get("DOONA_LITE_SHA256", ""),
        }
        missing = [
            edition for edition, value in checksums.items() if not value
        ]
        if missing:
            return BuildResult.fatal(
                f"{pins_path} does not pin a checksum for "
                + ", ".join(missing)
            )

        tools = self._tools_root(ctx)
        doona = self._doona_dir(ctx)
        lite = doona + "-lite"
        marker = os.path.join(tools, ".doona-version")
        try:
            os.makedirs(tools, exist_ok=True)
        except OSError as exc:
            return BuildResult.fatal(f"cannot create {tools}: {exc}")

        installed = False
        try:
            with open(marker, "r", encoding="utf-8") as handle:
                installed = handle.read().strip() == version
        except OSError:
            installed = False
        if installed and all(
            os.path.isfile(os.path.join(path, "index.html"))
            for path in (doona, lite)
        ):
            log.info("doona %s already at %s", version, doona)
            self._env["HONK_DOONA_DIR"] = doona
            return BuildResult.success()

        staging = os.path.join(tools, f".doona-{version}.extract")
        try:
            for path in (doona, lite, staging):
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                elif os.path.lexists(path):
                    os.unlink(path)
            os.makedirs(staging)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot prepare the doona directory: {exc}"
            )

        for edition in ("doona", "doona-lite"):
            url = (
                "https://github.com/Zakkaus/doona/releases/download/"
                f"v{version}/{edition}-{version}.tar.gz"
            )
            archive = os.path.join(tools, f"{edition}-{version}.tar.gz")
            result = download_file(
                url, archive, sha256=checksums[edition]
            )
            if result.result != BUILD_SUCCESS:
                return result

            extracted = os.path.join(staging, edition)
            result = extract_archive(archive, extracted, kind="tar.gz")
            if result.result != BUILD_SUCCESS:
                return result

            # The fonts ship as a separate package and are not embedded.
            fonts = os.path.join(extracted, "fonts")
            shutil.rmtree(fonts, ignore_errors=True)
            if not os.path.isfile(os.path.join(extracted, "index.html")):
                return BuildResult.fatal(
                    f"{edition}-{version}.tar.gz has no index.html"
                )
            try:
                shutil.move(extracted, doona if edition == "doona" else lite)
                if os.path.lexists(archive):
                    os.unlink(archive)
            except OSError as exc:
                return BuildResult.fatal(
                    f"cannot install {edition} into {tools}: {exc}"
                )

        shutil.rmtree(staging, ignore_errors=True)
        try:
            with open(marker, "w", encoding="utf-8") as handle:
                handle.write(version + "\n")
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot record the doona version in {marker}: {exc}"
            )

        self._env["HONK_DOONA_DIR"] = doona
        log.info("doona %s -> %s", version, doona)
        return BuildResult.success()

    def _build_ebpf(self, ctx) -> BuildResult:
        return self._run_command(
            "cargo build eBPF",
            [
                "cargo",
                "build",
                "-j",
                str(self.jobs),
                "--locked",
                "--release",
                "-Zbuild-std=core",
                "--target",
                "bpfel-unknown-none",
            ],
            cwd=ctx.getBuildDir(),
            env=self._cargo_env(ctx),
            max_output=6000,
            log_path=os.path.join(
                ctx.getWorkspace(), "logs", "honk-ebpf-build.log"
            ),
        )

    def _check_btf(self, ctx) -> BuildResult:
        root = ctx.getBuildDir()
        object_path = os.path.join(
            root,
            "crates",
            "honk-ebpf",
            "target",
            "bpfel-unknown-none",
            "release",
            "honk-ebpf",
        )
        if not os.path.isfile(object_path):
            return BuildResult.fatal(
                f"eBPF object was not produced: {object_path}"
            )

        proc = run_tools.run(
            ["readelf", "-S", object_path],
            cwd=root,
            timeout=self.query_timeout,
            operation="readelf -S honk-ebpf",
        )
        if proc.returncode != 0:
            return BuildResult.fatal(
                run_tools.error_detail(
                    proc, "readelf -S honk-ebpf", program="readelf"
                )
            )
        if ".BTF" not in proc.stdout:
            return BuildResult.fatal(
                f"{object_path} has no .BTF section; remove RUSTFLAGS and "
                "CARGO_ENCODED_RUSTFLAGS, clean the eBPF target and rebuild"
            )

        # honk-core/build.rs embeds this object only when it can prove which
        # toolchain produced it; without the stamp it shells out to
        # `cargo +<nightly>` during the build instead of failing early.
        toolchain_file = os.path.join(
            root, "crates", "honk-ebpf", "rust-toolchain.toml"
        )
        try:
            channel = self._read_channel(toolchain_file)
        except (OSError, ValueError) as exc:
            return BuildResult.fatal(
                f"cannot read the eBPF toolchain pin: {exc}"
            )

        stamp = os.path.join(
            os.path.dirname(object_path), "honk-ebpf.toolchain"
        )
        try:
            with open(stamp, "w", encoding="utf-8") as handle:
                handle.write(channel)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot write eBPF toolchain stamp {stamp}: {exc}"
            )
        return BuildResult.success()

    def _ensure_unwind_library(self, ctx) -> BuildResult:
        """Publish ``libunwind.a`` for Rust's musl static link.

        Rust's std links the unwinder by name on musl
        (``#[link(name = "unwind", kind = "static")]``), while the OpenWrt SDK
        only ships GCC's own unwinder as ``libgcc_eh.a``.  That archive exports
        the same Itanium ``_Unwind_*`` API, so a copy under the expected name
        satisfies the link; the driver's later ``-lgcc_eh`` then adds nothing.
        """
        toolchain = self._sdk_toolchain_dir(ctx)
        if not toolchain:
            return BuildResult.fatal(
                "OpenWrt SDK toolchain is missing; "
                "run the 安装工具链 target first"
            )

        search_dirs = [os.path.join(toolchain, "lib")]
        search_dirs += sorted(
            glob.glob(os.path.join(toolchain, "lib", "gcc", "*", "*"))
        )
        for directory in search_dirs:
            if os.path.isfile(os.path.join(directory, "libunwind.a")):
                return BuildResult.success()

        for directory in search_dirs:
            source = os.path.join(directory, "libgcc_eh.a")
            if not os.path.isfile(source):
                continue
            destination = os.path.join(directory, "libunwind.a")
            try:
                shutil.copyfile(source, destination)
                os.chmod(destination, 0o644)
            except OSError as exc:
                return BuildResult.fatal(
                    f"cannot provide {destination}: {exc}"
                )
            log.info("libunwind.a -> %s (from libgcc_eh.a)", destination)
            return BuildResult.success()

        return BuildResult.fatal(
            f"cannot find libgcc_eh.a in {toolchain} to provide libunwind.a"
        )

    def _build_core(self, ctx) -> BuildResult:
        result = self._ensure_unwind_library(ctx)
        if result.result != BUILD_SUCCESS:
            return result
        try:
            env = self._sdk_env(ctx)
        except RuntimeError as exc:
            return BuildResult.fatal(str(exc))
        
        env.update(self._env)

        return self._run_command(
            f"cargo build honk-core ({self.arch})",
            [
                "cargo",
                "build",
                "-j",
                str(self.jobs),
                "--locked",
                "--release",
                "-p",
                "honk-core",
                "--no-default-features",
                "--features",
                self.features,
                "--target",
                self._rust_target,
            ],
            cwd=ctx.getBuildDir(),
            env=env,
            max_output=6000,
            log_path=os.path.join(
                ctx.getWorkspace(), "logs", "honk-core-build.log"
            ),
        )

    def _check_binary_arch(self, ctx) -> BuildResult:
        binary = self._binary_path(ctx)
        if not os.path.isfile(binary):
            return BuildResult.fatal(
                f"honk-core was not produced: {binary}"
            )

        proc = run_tools.run(
            ["file", "-b", binary],
            cwd=ctx.getBuildDir(),
            timeout=self.query_timeout,
            operation="file honk-core",
        )
        if proc.returncode != 0:
            return BuildResult.fatal(
                run_tools.error_detail(
                    proc, "file honk-core", program="file"
                )
            )
        marker = self._target["file_marker"]
        output = proc.stdout.strip()
        if marker not in output:
            return BuildResult.fatal(
                f"honk-core architecture mismatch for {self.arch}: "
                f"expected {marker!r}, got {output!r}"
            )
        return BuildResult.success()

    def _copy_binary(self, ctx) -> BuildResult:
        source = self._binary_path(ctx)
        dest_dir = self._openwrt_honk_files(ctx)
        dest = os.path.join(dest_dir, "honk-core")
        try:
            os.makedirs(dest_dir, exist_ok=True)
            shutil.copy2(source, dest)
            os.chmod(dest, 0o755)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot install honk-core into {dest_dir}: {exc}"
            )
        log.info("honk-core -> %s", dest)
        return BuildResult.success()

    def _copy_license(self, ctx) -> BuildResult:
        candidates = (
            os.path.join(self._honk_src_root(ctx), "LICENSE"),
            os.path.join(self._openwrt_honk_root(ctx), "LICENSE"),
        )
        source = next(
            (path for path in candidates if os.path.isfile(path)), None
        )
        if source is None:
            return BuildResult.fatal(
                "cannot find LICENSE in honk-src or openwrt-honk"
            )

        dest_dir = self._openwrt_honk_files(ctx)
        dest = os.path.join(dest_dir, "LICENSE")
        try:
            os.makedirs(dest_dir, exist_ok=True)
            shutil.copy2(source, dest)
            os.chmod(dest, 0o644)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot install LICENSE into {dest_dir}: {exc}"
            )
        log.info("LICENSE -> %s", dest)
        return BuildResult.success()

    def _replace_makefile(self, ctx) -> BuildResult:
        repo_root = os.path.dirname(os.path.abspath(__file__))
        template = os.path.join(repo_root, "Makefile")
        dest = os.path.join(
            self._openwrt_honk_root(ctx), "honk", "Makefile"
        )

        if not os.path.isfile(template):
            return BuildResult.fatal(
                f"local honk Makefile template is missing: {template}"
            )
        try:
            content = self._read_text(template)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot read {template}: {exc}"
            )
        if "files/honk-core" not in content:
            return BuildResult.fatal(
                f"{template} does not install from files/honk-core"
            )

        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy2(template, dest)
            os.chmod(dest, 0o644)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot replace {dest}: {exc}"
            )
        log.info("honk Makefile -> %s", dest)
        return BuildResult.success()

    def _copy_openwrt_honk(self, ctx) -> BuildResult:
        if self.output is None:
            return BuildResult.success()

        source = os.path.abspath(self._openwrt_honk_root(ctx))
        if not os.path.isdir(source):
            return BuildResult.fatal(
                f"openwrt-honk tree was not created: {source}"
            )

        destination_root = os.path.abspath(
            os.path.expanduser(self.output)
        )
        destination = os.path.join(
            destination_root, self.openwrt_honk_dir
        )
        try:
            inside_source = os.path.commonpath([source, destination]) == source
        except ValueError:
            inside_source = False
        if inside_source:
            return BuildResult.fatal(
                f"cannot copy openwrt-honk inside itself: {destination}"
            )
        if os.path.exists(destination) and not os.path.isdir(destination):
            return BuildResult.fatal(
                f"copy destination is not a directory: {destination}"
            )

        try:
            shutil.copytree(
                source,
                destination,
                dirs_exist_ok=True,
                symlinks=True,
            )
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot copy {source} to {destination}: {exc}"
            )
        log.info("openwrt-honk -> %s", destination)
        return BuildResult.success()


honk = HonkBuilder(
    src=PackageSourceCode()
        .fetchFromGithub(owner="kenzok8", repo="openwrt-honk", dest="openwrt-honk")
        .fetchFromGithub(owner="daeuniverse", repo="honk", dest="honk-src"),
    openwrt_honk_dir = "openwrt-honk",
    honk_src_dir = "honk-src",
    output = "./",
    arch="aarch64",
)


if __name__ == "__main__":
    raise SystemExit(callBuildTarget(honk))
