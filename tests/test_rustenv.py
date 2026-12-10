import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lib.build import BUILD_FATAL, BUILD_SUCCESS, BuildCtx, BuildResult
from honk import rustenv as rustenv_module
from honk.rustenv import HonkRustEnv


HOST = "x86_64-unknown-linux-gnu"


def fake_run(args, **kwargs):
    """Return success for every command, creating rustup when installed."""
    command = list(args)
    if command and command[0].endswith("rustup") and command[1:] == ["show"]:
        return subprocess.CompletedProcess(
            command, 0, f"Default host: {HOST}\n", ""
        )
    if command and command[0].endswith("rustup-init"):
        env = kwargs.get("env") or {}
        rustup = os.path.join(env["CARGO_HOME"], "bin", "rustup")
        os.makedirs(os.path.dirname(rustup), exist_ok=True)
        with open(rustup, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\n")
        os.chmod(rustup, 0o755)
    if command[-1:] == ["--version"]:
        return subprocess.CompletedProcess(
            command, 0, "bpf-linker 0.11.0\n", ""
        )
    return subprocess.CompletedProcess(command, 0, "", "")


class HonkRustEnvTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.workspace = os.path.join(self.tmp, "ws")
        os.makedirs(self.workspace)
        self.ctx = BuildCtx(self.workspace)
        self.source = os.path.join(self.tmp, "honk-src")
        os.makedirs(os.path.join(self.source, "crates", "honk-ebpf"))
        self._write(
            os.path.join(self.source, "rust-toolchain.toml"), "1.100.0"
        )
        self._write(
            os.path.join(
                self.source, "crates", "honk-ebpf", "rust-toolchain.toml"
            ),
            "nightly-2026-10-20",
        )
        self.env = HonkRustEnv(source=lambda ctx: self.source)

    def _write(self, path, channel):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write('[toolchain]\nchannel = "%s"\n' % channel)

    def _install_root(self):
        return self.env.install_dir(self.ctx)

    def _make_installed(self):
        """Pretend everything is already in place."""
        root = self._install_root()
        for path in (
            os.path.join(root, "cargo", "bin", "rustup"),
            os.path.join(root, "bin", "bpf-linker"),
        ):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("#!/bin/sh\n")
            os.chmod(path, 0o755)

    # -- construction ---------------------------------------------------
    def test_requires_callable_source(self):
        with self.assertRaises(TypeError):
            HonkRustEnv(source="/tmp/source")

    def test_rejects_unknown_rust_target(self):
        with self.assertRaises(ValueError):
            HonkRustEnv(source=lambda ctx: "/tmp", rust_target="aarch64")

    # -- environment ----------------------------------------------------
    def test_env_injects_paths_and_clears_rustflags(self):
        with mock.patch.dict(
            os.environ,
            {"RUSTFLAGS": "-C target-cpu=native", "PATH": "/usr/bin"},
            clear=False,
        ):
            env = self.env.env(self.ctx)

        root = self._install_root()
        self.assertTrue(
            env["PATH"].startswith(
                os.path.join(root, "bin") + os.pathsep
                + os.path.join(root, "cargo", "bin")
            )
        )
        self.assertEqual(env["RUSTUP_HOME"], os.path.join(root, "rustup"))
        self.assertEqual(env["CARGO_HOME"], os.path.join(root, "cargo"))
        self.assertNotIn("RUSTFLAGS", env)
        self.assertNotIn("CARGO_ENCODED_RUSTFLAGS", env)
        self.assertNotIn("RUSTUP_TOOLCHAIN", env)
        # A full copy is required: make needs HOME, locale and proxies.
        self.assertIn("HOME", env)

    # -- prepare --------------------------------------------------------
    def test_prepare_reports_missing_source(self):
        env = HonkRustEnv(source=lambda ctx: os.path.join(self.tmp, "nope"))
        with mock.patch.object(
            rustenv_module.shutil, "which", return_value="/usr/bin/tool"
        ):
            result = env.prepare(self.ctx)
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("not checked out", result.fail_msg)

    def test_prepare_reports_missing_host_tools(self):
        with mock.patch.object(
            rustenv_module.shutil, "which", return_value=None
        ):
            result = self.env.prepare(self.ctx)
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("missing host tools", result.fail_msg)

    def test_prepare_installs_everything(self):
        with mock.patch.object(
            rustenv_module.shutil, "which", return_value="/usr/bin/tool"
        ), mock.patch.object(
            rustenv_module,
            "host_rustup_triple",
            return_value="x86_64-unknown-linux-gnu",
        ), mock.patch.object(
            rustenv_module,
            "host_bpf_linker_asset",
            return_value="x86_64-unknown-linux-musl",
        ), mock.patch.object(
            rustenv_module, "download_file", wraps=self._fake_download
        ) as download, mock.patch.object(
            rustenv_module.run_tools, "run", side_effect=fake_run
        ), mock.patch.object(
            HonkRustEnv, "_installed_toolchains", return_value=()
        ):
            result = self.env.prepare(self.ctx)

        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertTrue(os.path.isfile(os.path.join(self._install_root(), "cargo", "bin", "rustup")))
        self.assertTrue(os.path.isfile(os.path.join(self._install_root(), "bin", "bpf-linker")))
        urls = [call.args[0] for call in download.call_args_list]
        self.assertTrue(any("rustup/archive/1.28.2" in url for url in urls))
        self.assertTrue(any("bpf-linker/releases" in url for url in urls))

    def test_prepare_is_idempotent_when_installed(self):
        self._make_installed()
        with mock.patch.object(
            rustenv_module.shutil, "which", return_value="/usr/bin/tool"
        ), mock.patch.object(
            rustenv_module, "download_file"
        ) as download, mock.patch.object(
            rustenv_module.run_tools, "run", side_effect=fake_run
        ), mock.patch.object(
            rustenv_module,
            "host_rustup_triple",
            return_value="x86_64-unknown-linux-gnu",
        ), mock.patch.object(
            HonkRustEnv,
            "_installed_toolchains",
            return_value=(
                "1.100.0-x86_64-unknown-linux-gnu",
                "nightly-2026-10-20-x86_64-unknown-linux-gnu",
            ),
        ):
            result = self.env.prepare(self.ctx)

        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        download.assert_not_called()

    def test_host_triple_follows_the_libc(self):
        cases = (
            ("glibc", "x86_64-unknown-linux-gnu"),
            ("musl", "x86_64-unknown-linux-musl"),
        )
        for libc, expected in cases:
            with mock.patch.object(
                rustenv_module.platform, "system", return_value="Linux"
            ), mock.patch.object(
                rustenv_module.platform, "machine", return_value="x86_64"
            ), mock.patch.object(
                rustenv_module.platform, "libc_ver",
                return_value=(libc, "2.35"),
            ):
                self.assertEqual(
                    rustenv_module.host_rustup_triple(), expected
                )

    def test_host_triple_rejects_non_linux(self):
        with mock.patch.object(
            rustenv_module.platform, "system", return_value="Darwin"
        ):
            with self.assertRaises(ValueError):
                rustenv_module.host_rustup_triple()

    def test_expected_toolchain_uses_the_host(self):
        with mock.patch.object(
            rustenv_module,
            "host_rustup_triple",
            return_value="x86_64-unknown-linux-gnu",
        ):
            self.assertEqual(
                self.env.expected_toolchain("1.100.0"),
                "1.100.0-x86_64-unknown-linux-gnu",
            )

    def test_musl_only_install_is_replaced_by_the_gnu_toolchain(self):
        self._make_installed()
        seen = []

        def recording_run(args, **kwargs):
            seen.append(list(args))
            return fake_run(args, **kwargs)

        with mock.patch.object(
            rustenv_module.shutil, "which", return_value="/usr/bin/tool"
        ), mock.patch.object(
            rustenv_module,
            "host_rustup_triple",
            return_value="x86_64-unknown-linux-gnu",
        ), mock.patch.object(
            rustenv_module, "download_file"
        ), mock.patch.object(
            rustenv_module.run_tools, "run", side_effect=recording_run
        ), mock.patch.object(
            HonkRustEnv,
            "_installed_toolchains",
            return_value=(
                "1.100.0-x86_64-unknown-linux-musl",
                "nightly-2026-10-20-x86_64-unknown-linux-musl",
            ),
        ):
            result = self.env.prepare(self.ctx)

        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        installs = [
            args for args in seen
            if "toolchain" in args and "install" in args
        ]
        self.assertTrue(installs, "gnu toolchains were not installed")
        joined = [" ".join(args) for args in installs]
        self.assertTrue(
            any("1.100.0" in line for line in joined),
            joined,
        )
        self.assertTrue(
            any("nightly-2026-10-20" in line for line in joined),
            joined,
        )

    def test_wrong_host_rustup_is_replaced_and_caches_kept(self):
        self._make_installed()
        registry = os.path.join(self._install_root(), "cargo", "registry")
        os.makedirs(registry)
        with open(os.path.join(registry, "keep"), "w", encoding="utf-8") as handle:
            handle.write("cache\n")

        hosts = iter(["x86_64-unknown-linux-musl", HOST])
        with mock.patch.object(
            rustenv_module.shutil, "which", return_value="/usr/bin/tool"
        ), mock.patch.object(
            rustenv_module, "host_rustup_triple", return_value=HOST
        ), mock.patch.object(
            rustenv_module, "download_file", wraps=self._fake_download
        ) as download, mock.patch.object(
            rustenv_module.run_tools, "run", side_effect=fake_run
        ), mock.patch.object(
            HonkRustEnv, "_rustup_host", side_effect=lambda ctx: next(hosts)
        ), mock.patch.object(
            HonkRustEnv, "_installed_toolchains", return_value=()
        ):
            result = self.env.prepare(self.ctx)

        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        download.assert_called()          # rustup-init was fetched again
        self.assertTrue(
            os.path.isfile(os.path.join(registry, "keep")),
            "the Cargo registry cache must survive the rustup replacement",
        )

    def test_verify_uses_the_full_toolchain_name(self):
        seen = []

        def recording_run(args, **kwargs):
            seen.append(list(args))
            return fake_run(args, **kwargs)

        self._make_installed()
        with mock.patch.object(
            rustenv_module.shutil, "which", return_value="/usr/bin/tool"
        ), mock.patch.object(
            rustenv_module, "host_rustup_triple", return_value=HOST
        ), mock.patch.object(
            rustenv_module, "download_file"
        ), mock.patch.object(
            rustenv_module.run_tools, "run", side_effect=recording_run
        ), mock.patch.object(
            HonkRustEnv, "_installed_toolchains",
            return_value=(
                f"1.100.0-{HOST}", f"nightly-2026-10-20-{HOST}",
            ),
        ):
            result = self.env.prepare(self.ctx)

        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        versions = [
            args for args in seen
            if args[:1] == ["rustc"] and args[-1] == "--version"
        ]
        self.assertIn(["rustc", f"+1.100.0-{HOST}", "--version"], versions)
        self.assertIn(
            ["rustc", f"+nightly-2026-10-20-{HOST}", "--version"], versions
        )

    def _fake_download(self, url, dest, *, sha256=""):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if dest.endswith(".tar.zst"):
            # Pretend zstd/tar unpacked the archive.
            binary = os.path.join(self._install_root(), "bin", "bpf-linker")
            with open(binary, "w", encoding="utf-8") as handle:
                handle.write("#!/bin/sh\n")
            os.chmod(binary, 0o755)
        else:
            with open(dest, "w", encoding="utf-8") as handle:
                handle.write("#!/bin/sh\n")
        return BuildResult.success()


if __name__ == "__main__":
    unittest.main()