import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lib.build import BUILD_FATAL, BuildCtx
from honk.honk import HonkBuilder


TOOLCHAIN_NAME = "toolchain-aarch64_cortex-a53_gcc-14.3.0_musl"
TOOLCHAIN_PREFIX = "aarch64-openwrt-linux-musl"


def make_builder(**kwargs) -> HonkBuilder:
    settings = dict(
        arch="aarch64",
        openwrt_honk_dir="openwrt-honk",
        honk_src_dir="honk-src",
        output=None,
    )
    settings.update(kwargs)
    return HonkBuilder(**settings)


def make_sdk(
    workspace: str,
    *,
    tools=("gcc", "g++", "ar", "ranlib"),
    sysroot: bool = True,
) -> HonkBuilder:
    """Create a fake SDK tree under ``<workspace>/tools``."""
    builder = make_builder()
    ctx = BuildCtx(workspace)
    sdk_root = builder._sdk_root(ctx)
    toolchain = os.path.join(sdk_root, "staging_dir", TOOLCHAIN_NAME)
    bin_dir = os.path.join(toolchain, "bin")
    os.makedirs(bin_dir)
    for name in tools:
        path = os.path.join(bin_dir, f"{TOOLCHAIN_PREFIX}-{name}")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\n")
        os.chmod(path, 0o755)
    for directory in ("include", "usr/include"):
        os.makedirs(os.path.join(toolchain, directory))
    if sysroot:
        target = os.path.join(
            sdk_root, "staging_dir", "target-aarch64_cortex-a53_musl"
        )
        os.makedirs(os.path.join(target, "usr", "include"))
    return builder


class HonkBuilderTests(unittest.TestCase):
    def test_only_aarch64_is_supported(self):
        self.assertEqual(
            sorted(HonkBuilder.ARCH_TARGETS), ["aarch64"]
        )
        with self.assertRaises(ValueError):
            make_builder(arch="x86_64")

    def test_sdk_pin_is_consistent(self):
        self.assertTrue(
            HonkBuilder.SDK_URL.endswith(HonkBuilder.SDK_ARCHIVE)
        )
        self.assertIn(HonkBuilder.SDK_VERSION, HonkBuilder.SDK_URL)
        self.assertIn(HonkBuilder.SDK_TARGET, HonkBuilder.SDK_URL)
        self.assertTrue(HonkBuilder.SDK_URL.startswith("https://"))
        self.assertEqual(len(HonkBuilder.SDK_SHA256), 64)
        int(HonkBuilder.SDK_SHA256, 16)
        self.assertEqual(
            HonkBuilder.SDK_ARCHIVE.rsplit(".", 1)[-1], "zst"
        )

    def test_plan_installs_sdk_not_zig(self):
        builder = make_builder()
        plan = builder.getBuildPlan(["更新openwrt-honk"])
        descriptions = [
            step.description
            for entry in plan
            for step in entry.iter_steps()
        ]
        self.assertIn("download and extract OpenWrt SDK", descriptions)
        self.assertIn("cargo build honk-core", descriptions)
        self.assertFalse(
            [text for text in descriptions if "Zig" in text or "zig" in text]
        )

    def test_toolchain_is_discovered(self):
        with tempfile.TemporaryDirectory() as workspace:
            builder = make_sdk(workspace)
            ctx = BuildCtx(workspace)
            self.assertEqual(
                os.path.basename(builder._sdk_toolchain_dir(ctx)),
                TOOLCHAIN_NAME,
            )
            result = builder._check_sdk_tools(
                builder._sdk_toolchain_dir(ctx)
            )
            self.assertEqual(result.result, 0, result.fail_msg)

    def test_missing_gpp_is_fatal(self):
        with tempfile.TemporaryDirectory() as workspace:
            builder = make_sdk(workspace, tools=("gcc", "ar", "ranlib"))
            ctx = BuildCtx(workspace)
            result = builder._check_sdk_tools(
                builder._sdk_toolchain_dir(ctx)
            )
            self.assertEqual(result.result, BUILD_FATAL)
            self.assertIn("g++", result.fail_msg)

    def test_no_sdk_reports_toolchain_missing(self):
        with tempfile.TemporaryDirectory() as workspace:
            builder = make_builder()
            ctx = BuildCtx(workspace)
            self.assertEqual(builder._sdk_toolchain_dir(ctx), "")
            with self.assertRaises(RuntimeError) as caught:
                builder._sdk_env(ctx)
            self.assertIn("安装工具链", str(caught.exception))

    def test_sdk_env_wires_cross_toolchain(self):
        with tempfile.TemporaryDirectory() as workspace:
            builder = make_sdk(workspace)
            ctx = BuildCtx(workspace)
            env = builder._sdk_env(ctx)

            toolchain = builder._sdk_toolchain_dir(ctx)
            bin_dir = os.path.join(toolchain, "bin")
            self.assertEqual(
                env["CC_aarch64_unknown_linux_musl"],
                os.path.join(bin_dir, f"{TOOLCHAIN_PREFIX}-gcc"),
            )
            self.assertEqual(
                env["CXX_aarch64_unknown_linux_musl"],
                os.path.join(bin_dir, f"{TOOLCHAIN_PREFIX}-g++"),
            )
            self.assertEqual(
                env["AR_aarch64_unknown_linux_musl"],
                os.path.join(bin_dir, f"{TOOLCHAIN_PREFIX}-ar"),
            )
            self.assertEqual(
                env["CARGO_TARGET_AARCH64_UNKNOWN_LINUX_MUSL_LINKER"],
                os.path.join(bin_dir, f"{TOOLCHAIN_PREFIX}-gcc"),
            )
            rustflags = env[
                "CARGO_TARGET_AARCH64_UNKNOWN_LINUX_MUSL_RUSTFLAGS"
            ]
            self.assertIn("+crt-static", rustflags)
            self.assertIn("link-self-contained=no", rustflags)

            bindgen = env["BINDGEN_EXTRA_CLANG_ARGS"]
            sysroot = builder._sdk_sysroot(ctx)
            self.assertNotIn("--sysroot", bindgen)
            self.assertIn(f"-isystem {os.path.join(toolchain, 'include')}", bindgen)
            self.assertIn(
                f"-isystem {os.path.join(sysroot, 'usr', 'include')}",
                bindgen,
            )
            self.assertIn(os.path.join(toolchain, "bin"), env["PATH"])
            self.assertEqual(env["STAGING_DIR"], sysroot)
            self.assertTrue(
                env["STAGING_DIR_HOST"].endswith(
                    os.path.join("staging_dir", "host")
                )
            )

            cmake_file = env.get("CMAKE_TOOLCHAIN_FILE", "")
            self.assertTrue(os.path.isfile(cmake_file), cmake_file)
            with open(cmake_file, encoding="utf-8") as handle:
                toolchain_cmake = handle.read()
            self.assertIn("set(CMAKE_SYSTEM_NAME Linux)", toolchain_cmake)
            self.assertIn("set(CMAKE_SYSTEM_PROCESSOR aarch64)", toolchain_cmake)
            self.assertIn(
                f'set(CMAKE_C_COMPILER "{os.path.join(bin_dir, f"{TOOLCHAIN_PREFIX}-gcc")}")',
                toolchain_cmake,
            )
            self.assertIn(
                f'set(CMAKE_CXX_COMPILER "{os.path.join(bin_dir, f"{TOOLCHAIN_PREFIX}-g++")}")',
                toolchain_cmake,
            )
            self.assertNotIn("CMAKE_SYSROOT", toolchain_cmake)
            self.assertIn("set(HAVE_STD_REGEX ON", toolchain_cmake)
            self.assertIn("set(HAVE_STEADY_CLOCK ON", toolchain_cmake)

    def test_failing_command_writes_build_log(self):
        with tempfile.TemporaryDirectory() as workspace:
            builder = make_builder()
            ctx = BuildCtx(workspace)
            log_path = os.path.join(workspace, "logs", "honk-core.log")
            result = builder._run_command(
                "failing command",
                ["sh", "-c", "echo boom >&2; exit 1"],
                cwd=workspace,
                log_path=log_path,
                max_output=200,
            )
            self.assertEqual(result.result, BUILD_FATAL)
            self.assertIn(log_path, result.fail_msg)
            self.assertTrue(os.path.isfile(log_path))
            with open(log_path, encoding="utf-8") as handle:
                self.assertIn("boom", handle.read())

    def test_unwind_library_is_provided(self):
        with tempfile.TemporaryDirectory() as workspace:
            builder = make_sdk(workspace)
            ctx = BuildCtx(workspace)
            gcc_lib = os.path.join(
                builder._sdk_toolchain_dir(ctx),
                "lib",
                "gcc",
                "aarch64-openwrt-linux-musl",
                "14.3.0",
            )
            os.makedirs(gcc_lib)
            gcc_eh = os.path.join(gcc_lib, "libgcc_eh.a")
            with open(gcc_eh, "wb") as handle:
                handle.write(b"!<arch>\n")

            result = builder._ensure_unwind_library(ctx)
            self.assertEqual(result.result, 0, result.fail_msg)

            unwind = os.path.join(gcc_lib, "libunwind.a")
            self.assertTrue(os.path.isfile(unwind))
            with open(unwind, "rb") as handle:
                self.assertEqual(handle.read(), b"!<arch>\n")

            # Idempotent: an existing libunwind.a is left alone.
            with open(unwind, "wb") as handle:
                handle.write(b"existing")
            self.assertEqual(
                builder._ensure_unwind_library(ctx).result, 0
            )
            with open(unwind, "rb") as handle:
                self.assertEqual(handle.read(), b"existing")

    def test_unwind_library_requires_gcc_eh(self):
        with tempfile.TemporaryDirectory() as workspace:
            builder = make_sdk(workspace)
            ctx = BuildCtx(workspace)
            result = builder._ensure_unwind_library(ctx)
            self.assertEqual(result.result, BUILD_FATAL)
            self.assertIn("libgcc_eh.a", result.fail_msg)

    def test_sysroot_is_empty_without_target_staging(self):
        with tempfile.TemporaryDirectory() as workspace:
            builder = make_sdk(workspace, sysroot=False)
            ctx = BuildCtx(workspace)
            self.assertEqual(builder._sdk_sysroot(ctx), "")
            env = builder._sdk_env(ctx)
            bindgen = env["BINDGEN_EXTRA_CLANG_ARGS"]
            self.assertNotIn("--sysroot", bindgen)
            # Never leave STAGING_DIR unset: the SDK's gcc specs would then
            # expand to the host's /usr/include and /usr/lib.
            self.assertEqual(
                env["STAGING_DIR"],
                os.path.join(
                    builder._sdk_root(ctx), HonkBuilder.SDK_SYSROOT_DIR
                ),
            )


if __name__ == "__main__":
    unittest.main()
