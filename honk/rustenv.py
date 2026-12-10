"""Install the Rust toolchain honk's in-tree build expects.

`daeuniverse/openwrt-packages` builds `honk-core` from source inside the
OpenWrt tree (`honk/build.sh`).  That script expects `cargo`, `rustc`, `rustup`
and `bpf-linker` on `PATH`, with the toolchains pinned by the honk checkout's
own `rust-toolchain.toml` files; it compiles with OpenWrt's gcc/g++ and does
not need Zig.

This module installs that environment below the build workspace and hands the
OpenWrt target an environment overlay, so a plain `make` in the firmware tree
can compile honk without anything pre-installed on the host.  Recipes only
declare it:

    honk_rust_env = HonkRustEnv(source=lambda ctx: os.path.join(
        ctx.getBuildDir(), "op", "feeds", "daeuniverse", "honk", "src"))
    OpenWrt(..., buildEnv=honk_rust_env)
"""

from __future__ import annotations

import logging
import os
import platform
import shutil
from typing import Callable

from lib.arguments import ArgumentValidator
from lib.build import BUILD_SUCCESS, BuildCtx, BuildResult
from lib.tools import run as run_tools
from lib.tools.download import download_file

from honk.honk import host_bpf_linker_asset, read_toolchain_channel

log = logging.getLogger("openwrt-build")

#: OpenWrt arch_packages -> Rust target handled by honk's build.sh.
DEFAULT_RUST_TARGET = "aarch64-unknown-linux-musl"

#: Host repository used by `rustup-init`; the archive path is immutable.
RUSTUP_VERSION = "1.28.2"
#: Both flavours are pinned: a glibc host installs native gnu toolchains, a musl
#: host installs musl ones.  Using the musl build on a glibc machine would make
#: rustup install x86_64-unknown-linux-musl host toolchains there.
RUSTUP_INIT_SHA256 = {
    "x86_64-unknown-linux-gnu": (
        "20a06e644b0d9bd2fbdbfd52d42540bdde820ea7df86e92e533c073da0cdd43c"
    ),
    "x86_64-unknown-linux-musl": (
        "e6599a1c7be58a2d8eaca66a80e0dc006d87bbcf780a58b7343d6e14c1605cb2"
    ),
    "aarch64-unknown-linux-gnu": (
        "e3853c5a252fca15252d07cb23a1bdd9377a8c6f3efa01531109281ae47f841c"
    ),
    "aarch64-unknown-linux-musl": (
        "a97c8f56d7462908695348dd8c71ea6740c138ce303715793a690503a94fc9a9"
    ),
}

#: aya-rs prebuilt linker; mirrors openwrt-honk/ci/pins.env.
BPF_LINKER_VERSION = "0.11.0"
BPF_LINKER_SHA256 = (
    "10f62ba9ab7e544d538370552660efcb4f1a19153d5752bbf0f6b51f3bada450"
)

REQUIRED_HOST_TOOLS = ("tar", "zstd")

BUILD_TIMEOUT = 3600
QUERY_TIMEOUT = 120


def host_rustup_triple() -> str:
    """Return the rustup-init host triple for this build host.

    A glibc machine must use the gnu build: rustup installs toolchains for the
    triple it was built for, so the musl build would install
    ``x86_64-unknown-linux-musl`` host toolchains on a glibc box.
    """
    if platform.system() != "Linux":
        raise ValueError(
            "the honk Rust environment supports Linux build hosts only; "
            f"got {platform.system()!r}"
        )

    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        arch = "x86_64"
    elif machine in ("aarch64", "arm64"):
        arch = "aarch64"
    else:
        raise ValueError(
            f"unsupported build host architecture: {platform.machine()!r}"
        )

    libc = platform.libc_ver()[0].lower()
    if libc == "musl":
        return f"{arch}-unknown-linux-musl"
    if libc == "glibc":
        return f"{arch}-unknown-linux-gnu"
    # Unknown libc (python may report ""): a musl loader is decisive,
    # otherwise glibc is the safe default for Linux build machines.
    if os.path.exists(f"/lib/ld-musl-{arch}.so.1"):
        return f"{arch}-unknown-linux-musl"
    return f"{arch}-unknown-linux-gnu"


class HonkRustEnv:
    """Install and expose the Rust toolchain used by honk's build.sh."""

    def __init__(
        self,
        source: Callable[[BuildCtx], str],
        *,
        rust_target: str = DEFAULT_RUST_TARGET,
        toolchain_root: str = "tools/honk-rust",
        build_timeout: int = BUILD_TIMEOUT,
        query_timeout: int = QUERY_TIMEOUT,
    ) -> None:
        """Create the environment provider.

        ``source`` maps a :class:`BuildCtx` to the checked-out honk source tree
        (``feeds/<feed>/honk/src``), which is where both toolchain pins live.
        ``toolchain_root`` is a workspace-relative directory; everything the
        environment needs is installed below it.
        """
        validator = ArgumentValidator()
        if not callable(source):
            raise TypeError("source must be a callable returning a path")
        rust_target = validator.validate(
            rust_target,
            "rust target",
            str,
            non_empty=True,
            pattern=r"[A-Za-z0-9_]+-[A-Za-z0-9_]+-linux-[A-Za-z0-9_]+",
        )
        toolchain_root = validator.validate(
            toolchain_root, "toolchain root", str, non_empty=True
        )
        self.source = source
        self.rust_target = rust_target
        self.toolchain_root = toolchain_root
        self.build_timeout = build_timeout
        self.query_timeout = query_timeout

    # -- locations -----------------------------------------------------
    def install_dir(self, ctx: BuildCtx) -> str:
        return os.path.join(ctx.getWorkspace(), self.toolchain_root)

    def _bin_dir(self, ctx: BuildCtx) -> str:
        return os.path.join(self.install_dir(ctx), "bin")

    def _cargo_home(self, ctx: BuildCtx) -> str:
        return os.path.join(self.install_dir(ctx), "cargo")

    def _rustup_home(self, ctx: BuildCtx) -> str:
        return os.path.join(self.install_dir(ctx), "rustup")

    def _rustup(self, ctx: BuildCtx) -> str:
        return os.path.join(self._cargo_home(ctx), "bin", "rustup")

    # -- environment ----------------------------------------------------
    def env(self, ctx: BuildCtx) -> dict[str, str]:
        """Return the full environment every honk-carrying ``make`` needs."""
        root = self.install_dir(ctx)
        env = os.environ.copy()
        env["PATH"] = os.pathsep.join(
            part
            for part in (
                self._bin_dir(ctx),
                os.path.join(self._cargo_home(ctx), "bin"),
                env.get("PATH", ""),
            )
            if part
        )
        env["RUSTUP_HOME"] = self._rustup_home(ctx)
        env["CARGO_HOME"] = self._cargo_home(ctx)
        for name in (
            "RUSTFLAGS",
            "CARGO_ENCODED_RUSTFLAGS",
            "RUSTUP_TOOLCHAIN",
        ):
            env.pop(name, None)
        log.debug("honk rust env root: %s", root)
        return env

    # -- preparation ----------------------------------------------------
    def prepare(self, ctx: BuildCtx) -> BuildResult:
        """Install rustup, both pinned toolchains and bpf-linker."""
        missing = [
            tool for tool in REQUIRED_HOST_TOOLS if shutil.which(tool) is None
        ]
        if missing:
            return BuildResult.fatal(
                "missing host tools for the honk Rust environment: "
                + ", ".join(missing)
                + " (Ubuntu/Debian: apt-get install "
                + " ".join(missing)
                + ")"
            )

        source = self.source(ctx)
        if not os.path.isdir(source):
            return BuildResult.fatal(
                f"honk sources are not checked out at {source}; "
                "run the feeds steps first"
            )

        try:
            stable = read_toolchain_channel(
                os.path.join(source, "rust-toolchain.toml")
            )
            nightly = read_toolchain_channel(
                os.path.join(
                    source, "crates", "honk-ebpf", "rust-toolchain.toml"
                )
            )
        except (OSError, ValueError) as exc:
            return BuildResult.fatal(
                f"cannot read honk toolchain pins: {exc}"
            )

        try:
            for path in (
                self._bin_dir(ctx),
                self._cargo_home(ctx),
                self._rustup_home(ctx),
            ):
                os.makedirs(path, exist_ok=True)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot create the honk Rust environment: {exc}"
            )

        for step in (
            lambda: self._install_rustup(ctx),
            lambda: self._install_toolchain(ctx, stable, nightly_variant=False),
            lambda: self._install_toolchain(ctx, nightly, nightly_variant=True),
            lambda: self._add_target(ctx, stable),
            lambda: self._install_bpf_linker(ctx),
        ):
            result = step()
            if result.result != BUILD_SUCCESS:
                return result

        return self._verify(ctx, stable, nightly)

    def _rustup_host(self, ctx: BuildCtx) -> str:
        """Return the host triple the installed rustup was built for."""
        proc = run_tools.run(
            [self._rustup(ctx), "show"],
            env=self.env(ctx),
            timeout=self.query_timeout,
            operation="rustup show",
        )
        if proc.returncode != 0:
            return ""
        for line in proc.stdout.splitlines():
            stripped = line.strip()
            if stripped.startswith("Default host:"):
                return stripped.split(":", 1)[1].strip()
        return ""

    def _reset_rustup(self, ctx: BuildCtx) -> BuildResult:
        """Drop a rustup built for another host, keeping the crate caches.

        ``cargo/registry`` and ``cargo/git`` are the expensive parts and are
        host independent; only ``cargo/bin`` and the rustup home go away.
        """
        paths = (
            os.path.join(self._cargo_home(ctx), "bin"),
            self._rustup_home(ctx),
        )
        for path in paths:
            try:
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                elif os.path.lexists(path):
                    os.unlink(path)
            except OSError as exc:
                return BuildResult.fatal(
                    f"cannot replace the existing rustup at {path}: {exc}"
                )
        try:
            os.makedirs(self._rustup_home(ctx), exist_ok=True)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot create {self._rustup_home(ctx)}: {exc}"
            )
        return BuildResult.success()

    def _install_rustup(self, ctx: BuildCtx) -> BuildResult:
        try:
            host = host_rustup_triple()
        except ValueError as exc:
            return BuildResult.fatal(str(exc))
        checksum = RUSTUP_INIT_SHA256.get(host)
        if not checksum:
            return BuildResult.fatal(
                f"no pinned rustup-init for build host {host}"
            )

        rustup = self._rustup(ctx)
        if os.path.isfile(rustup):
            current = self._rustup_host(ctx)
            if current == host:
                return BuildResult.success()
            log.warning(
                "rustup at %s was built for %s, replacing it with the %s build",
                rustup,
                current or "an unknown host",
                host,
            )
            result = self._reset_rustup(ctx)
            if result.result != BUILD_SUCCESS:
                return result

        binary = os.path.join(self._bin_dir(ctx), "rustup-init")
        url = (
            "https://static.rust-lang.org/rustup/archive/"
            f"{RUSTUP_VERSION}/{host}/rustup-init"
        )
        result = download_file(url, binary, sha256=checksum)
        if result.result != BUILD_SUCCESS:
            return result
        try:
            os.chmod(binary, 0o755)
        except OSError as exc:
            return BuildResult.fatal(f"cannot make {binary} executable: {exc}")

        result = self._run(
            ctx,
            [
                binary,
                "-y",
                "--no-modify-path",
                "--profile",
                "minimal",
                "--default-toolchain",
                "none",
            ],
            "install rustup",
        )
        if result.result != BUILD_SUCCESS:
            return result

        try:
            os.unlink(binary)
        except OSError:
            pass
        if not os.path.isfile(self._rustup(ctx)):
            return BuildResult.fatal(
                f"rustup was not installed at {self._rustup(ctx)}"
            )
        installed_host = self._rustup_host(ctx)
        if installed_host != host:
            return BuildResult.fatal(
                f"rustup was installed for {installed_host!r}, expected {host!r}"
            )
        return BuildResult.success()

    def _installed_toolchains(self, ctx: BuildCtx) -> tuple[str, ...]:
        proc = run_tools.run(
            [self._rustup(ctx), "toolchain", "list"],
            env=self.env(ctx),
            timeout=self.query_timeout,
            operation="rustup toolchain list",
        )
        if proc.returncode != 0:
            return ()
        return tuple(
            line.split()[0] for line in proc.stdout.splitlines() if line.strip()
        )

    def expected_toolchain(self, channel: str) -> str:
        """Return the rustup toolchain name for ``channel`` on this host."""
        return f"{channel}-{host_rustup_triple()}"

    def _install_toolchain(
        self, ctx: BuildCtx, channel: str, *, nightly_variant: bool
    ) -> BuildResult:
        installed = self._installed_toolchains(ctx)
        expected = self.expected_toolchain(channel)
        if expected in installed:
            if nightly_variant:
                return self._add_components(ctx, channel)
            return BuildResult.success()

        args = [
            self._rustup(ctx),
            "toolchain",
            "install",
            channel,
            "--profile",
            "minimal",
        ]
        if nightly_variant:
            args += [
                "--component",
                "rust-src",
                "--component",
                "llvm-tools",
            ]
        result = self._run(
            ctx, args, f"install Rust toolchain {channel}"
        )
        if result.result != BUILD_SUCCESS:
            return result
        return BuildResult.success()

    def _add_components(
        self, ctx: BuildCtx, channel: str
    ) -> BuildResult:
        proc = run_tools.run(
            [
                self._rustup(ctx),
                "component",
                "list",
                "--installed",
                "--toolchain",
                channel,
            ],
            env=self.env(ctx),
            timeout=self.query_timeout,
            operation="rustup component list",
        )
        if proc.returncode != 0:
            return BuildResult.fatal(
                run_tools.error_detail(
                    proc, "rustup component list", program="rustup"
                )
            )
        present = proc.stdout.split()
        wanted = [
            name for name in ("rust-src", "llvm-tools") if name not in present
        ]
        if not wanted:
            return BuildResult.success()
        return self._run(
            ctx,
            [
                self._rustup(ctx),
                "component",
                "add",
                "--toolchain",
                channel,
                *wanted,
            ],
            f"add components to {channel}",
        )

    def _add_target(self, ctx: BuildCtx, channel: str) -> BuildResult:
        proc = run_tools.run(
            [
                self._rustup(ctx),
                "target",
                "list",
                "--installed",
                "--toolchain",
                channel,
            ],
            env=self.env(ctx),
            timeout=self.query_timeout,
            operation="rustup target list",
        )
        if proc.returncode == 0 and self.rust_target in proc.stdout.split():
            return BuildResult.success()
        return self._run(
            ctx,
            [
                self._rustup(ctx),
                "target",
                "add",
                "--toolchain",
                channel,
                self.rust_target,
            ],
            f"rustup target add {self.rust_target}",
        )

    def _install_bpf_linker(self, ctx: BuildCtx) -> BuildResult:
        try:
            host = host_bpf_linker_asset()
        except ValueError as exc:
            return BuildResult.fatal(str(exc))

        binary = os.path.join(self._bin_dir(ctx), "bpf-linker")
        if os.path.isfile(binary):
            check = run_tools.run(
                [binary, "--version"],
                env=self.env(ctx),
                timeout=self.query_timeout,
                operation="bpf-linker --version",
            )
            if (
                check.returncode == 0
                and BPF_LINKER_VERSION in check.stdout
            ):
                return BuildResult.success()

        tag = f"v{BPF_LINKER_VERSION}"
        asset = f"bpf-linker-{host}.tar.zst"
        url = (
            "https://github.com/aya-rs/bpf-linker/releases/download/"
            f"{tag}/{asset}"
        )
        expected = (
            BPF_LINKER_SHA256 if host == "x86_64-unknown-linux-musl" else ""
        )
        if not expected:
            log.warning(
                "no pinned bpf-linker checksum for %s; downloading %s "
                "without hash verification",
                host,
                asset,
            )

        archive = os.path.join(self.install_dir(ctx), asset)
        tar_path = os.path.join(self.install_dir(ctx), "bpf-linker.tar")
        result = download_file(url, archive, sha256=expected)
        if result.result != BUILD_SUCCESS:
            return result

        result = self._run(
            ctx,
            ["zstd", "-d", "-f", archive, "-o", tar_path],
            "zstd decompress bpf-linker",
        )
        if result.result != BUILD_SUCCESS:
            return result

        result = self._run(
            ctx,
            ["tar", "-xf", tar_path, "-C", self._bin_dir(ctx)],
            "extract bpf-linker",
        )
        if result.result != BUILD_SUCCESS:
            return result

        if not os.path.isfile(binary):
            return BuildResult.fatal(
                f"bpf-linker archive did not contain {binary}"
            )
        try:
            os.chmod(binary, 0o755)
        except OSError as exc:
            return BuildResult.fatal(f"cannot make {binary} executable: {exc}")

        for leftover in (archive, tar_path):
            try:
                if os.path.lexists(leftover):
                    os.unlink(leftover)
            except OSError:
                pass
        return BuildResult.success()

    def _verify(
        self, ctx: BuildCtx, stable: str, nightly: str
    ) -> BuildResult:
        env = self.env(ctx)
        for channel in (stable, nightly):
            try:
                toolchain = self.expected_toolchain(channel)
            except ValueError as exc:
                return BuildResult.fatal(str(exc))
            operation = f"rustc +{toolchain} --version"
            proc = run_tools.run(
                ["rustc", f"+{toolchain}", "--version"],
                env=env,
                timeout=self.query_timeout,
                operation=operation,
            )
            if proc.returncode != 0:
                return BuildResult.fatal(
                    run_tools.error_detail(proc, operation, program="rustc")
                )
        proc = run_tools.run(
            ["bpf-linker", "--version"],
            env=env,
            timeout=self.query_timeout,
            operation="bpf-linker --version",
        )
        if proc.returncode != 0:
            return BuildResult.fatal(
                run_tools.error_detail(
                    proc, "bpf-linker --version", program="bpf-linker"
                )
            )
        log.info(
            "honk Rust environment ready at %s (%s, %s)",
            self.install_dir(ctx),
            stable,
            nightly,
        )
        return BuildResult.success()

    def _run(
        self, ctx: BuildCtx, args: list[str], operation: str
    ) -> BuildResult:
        proc = run_tools.run(
            args,
            cwd=self.install_dir(ctx),
            env=self.env(ctx),
            timeout=self.build_timeout,
            operation=operation,
        )
        if proc.returncode != 0:
            return BuildResult.fatal(
                run_tools.error_detail(proc, operation, program=args[0])
            )
        return BuildResult.success()
