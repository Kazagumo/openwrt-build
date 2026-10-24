"""Build honk-core locally and prepare kenzok8/openwrt-honk for OpenWrt.

The build follows upstream's ``doc/zh/how-to-start.md`` for the eBPF object
and honk-core, with musl cross-compilation through the Zig wrappers shipped in
the honk source tree.

``honk.py`` is a preparation recipe, not an OpenWrt firmware recipe:

1. fetch ``kenzok8/openwrt-honk`` (first) and ``daeuniverse/honk``;
2. install the pinned Rust toolchains and ``bpf-linker``;
3. build and verify the eBPF object;
4. cross-compile ``honk-core`` for ``HONK_ARCH``;
5. copy the binary and LICENSE into ``openwrt-honk/honk/files/``;
6. replace the fetched ``honk/Makefile`` with the local Makefile that installs
   from ``files/`` instead of downloading a Release asset;
7. optionally copy the prepared ``openwrt-honk`` tree into ``HONK_output``.

Prerequisites (Linux build host, see upstream documentation): Rust/rustup,
Cargo, Zig 0.14.1, Clang/LLVM, CMake, pkg-config, binutils/readelf, a C/C++
toolchain and network access to GitHub and crates.io.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from typing import Optional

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

log = logging.getLogger("openwrt-build")


class HonkBuilder(Package):
    """Prepare a locally built honk package on top of openwrt-honk."""

    # -- configuration -------------------------------------------------
    # Defaults; every value can be overridden through HonkBuilder(...).
    # HONK_ARCH / HONK_output additionally honour the environment.

    HONK_FEATURES = "clash-api,ebpf,rprx,native-api"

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
        "zig",
        "readelf",
        "file",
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

        super().__init__("honk", src)

        self.buildtarget = [
            BuildTarget("准备源码", ["获取源码"]),
            BuildTarget(
                "安装工具链",
                [
                    "检查构建环境",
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

    @staticmethod
    def _scope(relative: str):
        return lambda ctx: relative

    # -- source --------------------------------------------------------
    @build_step("检查构建环境")
    def _check_environment_steps(self) -> list[Step]:
        return [Step("check host build tools", self._check_host_tools)]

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
                "install pinned bpf-linker",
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
                "honk-src/doc/zh/how-to-start.md. Zig 0.14.1 is required "
                "for the musl cross build."
            )

        pins_path = os.path.join(
            self._openwrt_honk_root(ctx), "ci", "pins.env"
        )
        try:
            pins = self._read_env_file(pins_path)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot read {pins_path}: {exc}; run 准备源码 first"
            )
        expected_zig = pins.get("ZIG_VERSION", "")
        if not expected_zig:
            return BuildResult.fatal(
                f"{pins_path} does not pin ZIG_VERSION"
            )

        proc = run_tools.run(
            ["zig", "version"],
            cwd=ctx.getBuildDir(),
            timeout=self.query_timeout,
            operation="zig version",
        )
        if proc.returncode != 0:
            return BuildResult.fatal(
                run_tools.error_detail(proc, "zig version", program="zig")
            )
        actual_zig = proc.stdout.strip()
        if actual_zig != expected_zig:
            return BuildResult.fatal(
                f"expected Zig {expected_zig}, got {actual_zig!r}; "
                "install the pinned Zig release"
            )
        return BuildResult.success()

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
        if not version:
            return BuildResult.fatal(
                f"{pins_path} does not pin BPF_LINKER_VERSION"
            )

        result = self._run_command(
            "cargo install bpf-linker",
            [
                "cargo",
                "install",
                "bpf-linker",
                "--version",
                version,
            ],
            cwd=root,
        )
        if result.result != BUILD_SUCCESS:
            return result

        if shutil.which("bpf-linker") is None:
            return BuildResult.fatal(
                "bpf-linker was installed but is not on PATH; add the "
                "Cargo bin directory (usually ~/.cargo/bin) to PATH"
            )
        return BuildResult.success()

    def _build_ebpf(self, ctx) -> BuildResult:
        return self._run_command(
            "cargo build eBPF",
            [
                "cargo",
                "build",
                "--locked",
                "--release",
                "-Zbuild-std=core",
                "--target",
                "bpfel-unknown-none",
            ],
            cwd=ctx.getBuildDir(),
            env=self._clean_rust_env(),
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
        return BuildResult.success()

    def _build_core(self, ctx) -> BuildResult:
        root = ctx.getBuildDir()
        zig_bindgen = os.path.join(root, "ci", "zig-bindgen-env")
        if not os.path.isfile(zig_bindgen):
            return BuildResult.fatal(
                f"missing Zig bindgen helper: {zig_bindgen}"
            )

        proc = run_tools.run(
            [zig_bindgen, self._zig_target],
            cwd=root,
            timeout=self.query_timeout,
            operation=f"{zig_bindgen} {self._zig_target}",
        )
        if proc.returncode != 0:
            return BuildResult.fatal(
                run_tools.error_detail(
                    proc, "zig-bindgen-env", program=zig_bindgen
                )
            )

        env = self._clean_rust_env()
        target_key = self._rust_target.replace("-", "_")
        target_upper = target_key.upper()
        zigcc = os.path.join(root, "ci", "zigcc")
        zigcxx = os.path.join(root, "ci", "zigcxx")
        env.update(
            {
                "ZIGCC_TARGET": self._zig_target,
                f"CC_{target_key}": zigcc,
                f"CXX_{target_key}": zigcxx,
                f"CARGO_TARGET_{target_upper}_LINKER": zigcc,
                f"CARGO_TARGET_{target_upper}_RUSTFLAGS": (
                    "-C link-self-contained=no"
                ),
                "BINDGEN_EXTRA_CLANG_ARGS": proc.stdout.strip(),
            }
        )

        return self._run_command(
            f"cargo build honk-core ({self.arch})",
            [
                "cargo",
                "build",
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
        template = os.path.join(repo_root, "honk", "Makefile")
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
