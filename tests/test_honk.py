import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lib.build import BuildCtx
from honk.honk import HonkBuilder, honk as default_honk  # noqa: F401


ZIG_VERBOSE = """
clang version 20.0.0
Target: aarch64-linux-musl
Thread model: posix
InstalledDir: /opt/zig
 "/opt/zig/zig" -cc1 -triple aarch64-linux-musl -D _DEBUG -D NDEBUG \
-isystem /opt/zig/lib/libc/musl/include \
-isystem /opt/zig/lib/libc/musl/arch/aarch64 -x c /dev/null
"""


class HonkBuilderTests(unittest.TestCase):
    def test_upstream_commit_is_not_pinned(self):
        self.assertFalse(hasattr(sys.modules["honk.honk"], "HONK_REV"))

    def test_zig_version_fallback_default(self):
        self.assertEqual(HonkBuilder.ZIG_VERSION, "0.14.1")

    def test_plan_generates_zig_wrappers(self):
        builder = HonkBuilder(
            arch="aarch64",
            openwrt_honk_dir="openwrt-honk",
            honk_src_dir="honk-src",
        )
        plan = builder.getBuildPlan(["更新openwrt-honk"])
        descriptions = [
            step.description
            for entry in plan
            for step in entry.iter_steps()
        ]
        self.assertIn("write zigcc/zigcxx wrappers", descriptions)
        self.assertIn("cargo build honk-core", descriptions)
        self.assertIn("download pinned Zig", descriptions)

    def test_parse_zig_cc_verbose(self):
        args = HonkBuilder._parse_zig_cc_verbose(ZIG_VERBOSE)
        self.assertIn("--target=aarch64-linux-musl", args)
        self.assertIn("-isystem /opt/zig/lib/libc/musl/include", args)
        self.assertIn("-isystem /opt/zig/lib/libc/musl/arch/aarch64", args)
        self.assertIn("-DNDEBUG", args)
        self.assertNotIn("_DEBUG", args)

    def test_parse_plain_output_has_no_flags(self):
        self.assertEqual(HonkBuilder._parse_zig_cc_verbose("no flags"), "")

    def test_write_zig_wrappers(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ctx = BuildCtx(tmpdir)
            builder = HonkBuilder(
                arch="aarch64",
                openwrt_honk_dir="openwrt-honk",
                honk_src_dir="honk-src",
                output=None,
            )
            result = builder._write_zig_wrappers(ctx)
            self.assertEqual(result.result, 0, result.fail_msg)

            bin_dir = builder._wrapper_bin_dir(ctx)
            expected = {
                "zigcc": 'exec zig cc -target "$ZIGCC_TARGET"',
                "zigcxx": 'exec zig c++ -target "$ZIGCC_TARGET"',
            }
            for name, invocation in expected.items():
                path = os.path.join(bin_dir, name)
                self.assertTrue(os.path.isfile(path), path)
                self.assertTrue(os.access(path, os.X_OK), path)
                with open(path, encoding="utf-8") as handle:
                    content = handle.read()
                self.assertIn(invocation, content)
                self.assertIn("ZIGCC_TARGET", content)
                checked = subprocess.run(
                    ["sh", "-n", path],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_wrapper_strips_foreign_target_flags(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ctx = BuildCtx(tmpdir)
            builder = HonkBuilder(
                arch="aarch64",
                openwrt_honk_dir="openwrt-honk",
                honk_src_dir="honk-src",
                output=None,
            )
            self.assertEqual(
                builder._write_zig_wrappers(ctx).result, 0
            )

            # A stub zig records the arguments cmake would have passed.
            fakebin = os.path.join(tmpdir, "fakebin")
            os.makedirs(fakebin)
            with open(os.path.join(fakebin, "zig"), "w") as handle:
                handle.write('#!/bin/sh\necho "$@"\n')
            os.chmod(os.path.join(fakebin, "zig"), 0o755)

            wrapper = os.path.join(
                builder._wrapper_bin_dir(ctx), "zigcc"
            )
            env = dict(os.environ)
            env["PATH"] = os.pathsep.join(
                [fakebin, env.get("PATH", "")]
            )
            env["ZIGCC_TARGET"] = "aarch64-linux-musl"
            proc = subprocess.run(
                [
                    "sh",
                    wrapper,
                    "--target=x86_64-unknown-linux-musl",
                    "-O2",
                    "-target",
                    "aarch64-unknown-linux-gnu",
                    "-Wl,--fix-cortex-a53-843419",
                    "-c",
                    "foo.c",
                ],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(
                proc.stdout.split(),
                [
                    "cc",
                    "-target",
                    "aarch64-linux-musl",
                    "-O2",
                    "-c",
                    "foo.c",
                ],
            )


if __name__ == "__main__":
    unittest.main()