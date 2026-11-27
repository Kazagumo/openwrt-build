"""Build honk-core locally and prepare kenzok8/openwrt-honk for OpenWrt.

The upstream tree is always fetched at its default-branch HEAD; no commit is
pinned here.  Cross-compilation to musl uses Zig: upstream dropped its
``ci/zigcc``/``ci/zigcxx``/``ci/zig-bindgen-env`` helpers when it moved to
native Alpine container builds, so this recipe generates equivalent wrappers
and derives the bindgen target flags from ``zig cc -E -v`` itself.  No
container is required.

``honk.py`` is a preparation recipe, not an OpenWrt firmware recipe:

1. fetch ``kenzok8/openwrt-honk`` (first) and ``daeuniverse/honk``;
2. download the pinned Zig and prebuilt ``bpf-linker``, and install the
   pinned Rust toolchains;
3. generate the zigcc/zigcxx wrappers used by cmake in boring-sys;
4. build and verify the eBPF object and stamp its toolchain;
5. cross-compile ``honk-core`` for ``HONK_ARCH``;
6. copy the binary and LICENSE into ``openwrt-honk/honk/files/``;
7. replace the fetched ``honk/Makefile`` with the local Makefile that installs
   from ``files/`` instead of downloading a Release asset;
8. optionally copy the prepared ``openwrt-honk`` tree into ``HONK_output``.

Prerequisites (Linux build host, see upstream documentation): Rust/rustup,
Cargo, Clang/LLVM, CMake, pkg-config, binutils/readelf, zstd, tar, a C/C++
toolchain and network access to GitHub and crates.io.  Zig and bpf-linker are
downloaded automatically from their pinned upstream releases.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import sys
import tarfile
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
from lib.tools.download import download_file

log = logging.getLogger("openwrt-build")


class HonkBuilder(Package):
    """Prepare a locally built honk package on top of openwrt-honk."""

    # -- configuration -------------------------------------------------
    # Defaults; every value can be overridden through HonkBuilder(...).
    # HONK_ARCH / HONK_output additionally honour the environment.

    HONK_FEATURES = "clash-api,ebpf,rprx,native-api,jemalloc"

    # Zig is still the cross C/C++ toolchain: boring-sys builds BoringSSL,
    # which needs a C++ compiler for the musl target (musl-tools has no
    # musl-g++).  openwrt-honk/ci/pins.env normally pins the version; this
    # constant only covers the case where that key disappears upstream.
    ZIG_VERSION = "0.14.1"

    # OpenWrt/honk-core architecture mapping.  Only the architectures covered
    # by the upstream source-build documentation are enabled here.
    ARCH_TARGETS: dict[str, dict[str, str]] = {
        "x86_64": {
            "rust": "x86_64-unknown-linux-musl",
            "zig": "x86_64-linux-musl",
            "file_marker": "x86-64",
        },
        "aarch64": {
            "rust": "aarch64-unknown-linux-musl",
            "zig": "aarch64-linux-musl",
            "file_marker": "ARM aarch64",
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
                    "安装Zig",
                    "生成Zig包装器",
                    "安装Rust工具链",
                    "安装bpf-linker",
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

    # -- helpers -------------------------------------------------------
    @staticmethod
    def _read_text(path: str) -> str:
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read()

    @staticmethod
    def _read_channel(path: str) -> str:
        """Read ``channel = "..."`` from a rust-toolchain.toml file."""
        match = re.search(
            r'^\s*channel\s*=\s*"([^"]+)"',
            HonkBuilder._read_text(path),
            re.MULTILINE,
        )
        if match is None:
            raise ValueError(f"{path} has no toolchain channel")
        return match.group(1)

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
            return BuildResult.fatal(
                run_tools.error_detail(proc, description, program=args[0])
            )
        return BuildResult.success()

    @property
    def _target(self) -> dict[str, str]:
        return self.arch_targets[self.arch]

    @property
    def _rust_target(self) -> str:
        return self._target["rust"]

    @property
    def _zig_target(self) -> str:
        return self._target["zig"]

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

    def _zig_dir(self, ctx) -> str:
        return os.path.join(self._tools_root(ctx), "zig")

    def _with_tool_path(
        self, ctx, env: dict[str, str]
    ) -> dict[str, str]:
        current = env.get("PATH", "")
        env["PATH"] = os.pathsep.join(
            part
            for part in (
                self._bpf_linker_bin(ctx),
                self._zig_dir(ctx),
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

    def _wrapper_bin_dir(self, ctx) -> str:
        """Directory holding the generated zigcc/zigcxx wrappers."""
        return self._bpf_linker_bin(ctx)

    #: Generated by :meth:`_write_zig_wrappers`; ``%(compiler)s`` is ``cc`` or
    #: ``c++``.  Upstream used to ship these as ``ci/zigcc``/``ci/zigcxx``
    #: until it switched to native Alpine builds.
    _ZIG_WRAPPER = """#!/bin/sh
# Generated by honk/honk.py; do not edit.
#
# zig %(compiler)s wrapper for cross builds whose build systems inject
# clang-style target flags (boring-sys sets CMAKE_*_COMPILER_TARGET).  Zig
# rejects the Rust triple spelling (x86_64-unknown-linux-musl vs
# x86_64-linux-musl), so every target flag is stripped and ZIGCC_TARGET
# re-anchors the real target.  The filtered arguments are re-split on
# newlines on purpose: cmake and compiler invocations pass them pre-split and
# none contain spaces here.
if [ -z "${ZIGCC_TARGET:-}" ]; then
    echo "%(name)s: ZIGCC_TARGET is not set (e.g. x86_64-linux-musl)" >&2
    exit 1
fi

kept=
skip_next=0
for arg in "$@"; do
    if [ "$skip_next" = 1 ]; then
        skip_next=0
        continue
    fi
    case "$arg" in
        --target=*) ;;
        -target|--target) skip_next=1 ;;
        # rustc passes these for aarch64; zig's linker driver rejects them
        # (lld handles the errata workarounds itself).
        -Wl,--fix-cortex-a53-843419|-Wl,--fix-cortex-a53-835769) ;;
        *)
            kept="$kept
$arg"
            ;;
    esac
done

exec zig %(compiler)s -target "$ZIGCC_TARGET" $(printf '%%s' "$kept" | tail -n +2)
"""

    @staticmethod
    def _host_bpf_linker_asset() -> str:
        """Return the release asset triple for the build host."""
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

    @staticmethod
    def _host_zig_key() -> str:
        """Return the ziglang.org release key for the build host."""
        system = platform.system()
        machine = platform.machine().lower()
        if machine in ("x86_64", "amd64"):
            arch = "x86_64"
        elif machine in ("aarch64", "arm64"):
            arch = "aarch64"
        else:
            raise ValueError(
                "Zig has no prebuilt release for this host architecture: "
                f"{platform.machine()!r}"
            )

        if system == "Linux":
            return f"{arch}-linux"
        if system == "Darwin":
            return f"{arch}-macos"
        raise ValueError(
            "Zig prebuilt releases are supported only for Linux and "
            f"macOS hosts, not {system!r}"
        )

    @staticmethod
    def _scope(relative: str):
        return lambda ctx: relative

    # -- source --------------------------------------------------------
    @build_step("检查构建环境")
    def _check_environment_steps(self) -> list[Step]:
        return [Step("check host build tools", self._check_host_tools)]

    @build_step("安装Zig")
    def _install_zig_steps(self) -> list[Step]:
        return [Step("download pinned Zig", self._install_zig)]

    @build_step("生成Zig包装器")
    def _write_zig_wrappers_steps(self) -> list[Step]:
        return [Step("write zigcc/zigcxx wrappers", self._write_zig_wrappers)]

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
                "Zig and bpf-linker are downloaded from their pinned "
                "releases; no system Zig, cargo install, or host LLVM "
                "build is needed."
            )
        return BuildResult.success()

    def _install_zig(self, ctx) -> BuildResult:
        pins_path = os.path.join(
            self._openwrt_honk_root(ctx), "ci", "pins.env"
        )
        try:
            pins = self._read_env_file(pins_path)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot read {pins_path}: {exc}; run 准备源码 first"
            )

        version = pins.get("ZIG_VERSION", "")
        if not version:
            version = self.ZIG_VERSION
            log.warning(
                "%s does not pin ZIG_VERSION; falling back to %s",
                pins_path,
                version,
            )

        try:
            host = self._host_zig_key()
        except ValueError as exc:
            return BuildResult.fatal(str(exc))

        tools = self._tools_root(ctx)
        try:
            os.makedirs(tools, exist_ok=True)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot create tools directory {tools}: {exc}"
            )

        index_path = os.path.join(tools, "zig-index.json")
        result = download_file(
            "https://ziglang.org/download/index.json", index_path
        )
        if result.result != BUILD_SUCCESS:
            return result

        try:
            index = json.loads(self._read_text(index_path))
            entry = index[version][host]
            tarball = entry["tarball"]
            checksum = entry.get("shasum", "")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return BuildResult.fatal(
                f"cannot resolve Zig {version} for {host} from "
                f"{index_path}: {exc}"
            )
        if not checksum:
            return BuildResult.fatal(
                f"Zig {version} {host} has no published checksum"
            )

        archive = os.path.join(tools, f"zig-{host}-{version}.tar.xz")
        result = download_file(tarball, archive, sha256=checksum)
        if result.result != BUILD_SUCCESS:
            return result

        extract_dir = os.path.join(tools, ".zig-extract")
        try:
            shutil.rmtree(extract_dir, ignore_errors=True)
            with tarfile.open(archive, "r:xz") as handle:
                handle.extractall(extract_dir)
        except (OSError, tarfile.TarError) as exc:
            return BuildResult.fatal(
                f"cannot extract {archive}: {exc}"
            )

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
                f"unexpected Zig archive layout in {archive}: "
                f"{len(entries)} top-level directories"
            )

        destination = self._zig_dir(ctx)
        try:
            if os.path.isdir(destination) and not os.path.islink(
                destination
            ):
                shutil.rmtree(destination)
            elif os.path.lexists(destination):
                os.unlink(destination)
            shutil.move(entries[0], destination)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot install Zig into {destination}: {exc}"
            )

        binary = os.path.join(destination, "zig")
        if not os.path.isfile(binary):
            return BuildResult.fatal(
                f"Zig archive did not contain {binary}"
            )
        try:
            os.chmod(binary, 0o755)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot make {binary} executable: {exc}"
            )

        proc = run_tools.run(
            [binary, "version"],
            cwd=tools,
            timeout=self.query_timeout,
            operation="zig version",
        )
        if proc.returncode != 0:
            return BuildResult.fatal(
                run_tools.error_detail(
                    proc, "zig version", program=binary
                )
            )
        actual = proc.stdout.strip()
        if actual != version:
            return BuildResult.fatal(
                f"expected Zig {version}, got {actual!r}"
            )

        log.info("Zig %s -> %s", version, binary)
        return BuildResult.success()

    def _write_zig_wrappers(self, ctx) -> BuildResult:
        bin_dir = self._wrapper_bin_dir(ctx)
        try:
            os.makedirs(bin_dir, exist_ok=True)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot create wrapper directory {bin_dir}: {exc}"
            )

        for name, compiler in (("zigcc", "cc"), ("zigcxx", "c++")):
            path = os.path.join(bin_dir, name)
            content = self._ZIG_WRAPPER % {
                "name": name,
                "compiler": compiler,
            }
            try:
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(content)
                os.chmod(path, 0o755)
            except OSError as exc:
                return BuildResult.fatal(
                    f"cannot write {path}: {exc}"
                )

        log.info("zigcc/zigcxx -> %s", bin_dir)
        return BuildResult.success()

    def _bindgen_extra_clang_args(self, ctx) -> str:
        """Return ``BINDGEN_EXTRA_CLANG_ARGS`` for the zig musl target.

        boring-sys generates its bindings at build time; without the target's
        headers bindgen either picks up the host glibc or fails outright.  The
        flags are parsed from ``zig cc -E -v`` so they always match the
        installed Zig release.  Raises ``RuntimeError`` on failure.
        """
        zig = os.path.join(self._zig_dir(ctx), "zig")
        proc = run_tools.run(
            [
                zig,
                "cc",
                "-target",
                self._zig_target,
                "-E",
                "-x",
                "c",
                "/dev/null",
                "-v",
            ],
            cwd=ctx.getWorkspace(),
            env=self._cargo_env(ctx),
            timeout=self.query_timeout,
            operation=f"zig cc -E -v ({self._zig_target})",
        )
        if proc.returncode != 0:
            raise RuntimeError(
                run_tools.error_detail(
                    proc, "zig cc -E -v", program=zig
                )
            )

        output = f"{proc.stdout or ''}\n{proc.stderr or ''}"
        return self._parse_zig_cc_verbose(output)

    @staticmethod
    def _parse_zig_cc_verbose(output: str) -> str:
        """Turn ``zig cc -E -v`` output into bindgen clang arguments."""
        tokens = output.split()
        target = ""
        includes: list[str] = []
        defines: list[str] = []
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token in ("-triple", "-isystem", "-D") and index + 1 < len(tokens):
                value = tokens[index + 1]
                if token == "-triple":
                    target = value
                elif token == "-isystem":
                    includes.append(value)
                elif value != "_DEBUG":
                    defines.append(value)
                index += 2
                continue
            index += 1

        parts: list[str] = []
        if target:
            parts.append(f"--target={target}")
        for include in includes:
            parts.append(f"-isystem {include}")
        for define in defines:
            parts.append(f"-D{define}")
        return " ".join(parts)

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

    def _build_core(self, ctx) -> BuildResult:
        root = ctx.getBuildDir()
        bin_dir = self._wrapper_bin_dir(ctx)
        zigcc = os.path.join(bin_dir, "zigcc")
        zigcxx = os.path.join(bin_dir, "zigcxx")
        for path in (zigcc, zigcxx):
            if not os.path.isfile(path):
                return BuildResult.fatal(
                    f"missing generated Zig wrapper: {path}; "
                    "run the 安装工具链 target first"
                )

        env = self._cargo_env(ctx)
        try:
            bindgen_args = self._bindgen_extra_clang_args(ctx)
        except RuntimeError as exc:
            return BuildResult.fatal(str(exc))

        target_key = self._rust_target.replace("-", "_")
        target_upper = target_key.upper()
        env.update(
            {
                "ZIGCC_TARGET": self._zig_target,
                f"CC_{target_key}": zigcc,
                f"CXX_{target_key}": zigcxx,
                f"CARGO_TARGET_{target_upper}_LINKER": zigcc,
                f"CARGO_TARGET_{target_upper}_RUSTFLAGS": (
                    "-C link-self-contained=no"
                ),
                "BINDGEN_EXTRA_CLANG_ARGS": bindgen_args,
            }
        )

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
            cwd=root,
            env=env,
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
