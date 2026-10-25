import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from lib.tools import make as make_module
from lib.tools import run as run_module
from lib.tools.make import (
    MAKE_TIMEOUT,
    find_make,
    gnu_make_env,
    run_make,
)


class FindMakeTests(unittest.TestCase):
    def test_prefers_gmake(self):
        with mock.patch.object(
            run_module.shutil,
            "which",
            side_effect=lambda name: {
                "gmake": "/opt/homebrew/bin/gmake",
                "make": "/usr/bin/make",
            }.get(name),
        ):
            self.assertEqual(find_make(), "/opt/homebrew/bin/gmake")

    def test_falls_back_to_make(self):
        with mock.patch.object(
            run_module.shutil,
            "which",
            side_effect=lambda name: {
                "gmake": None,
                "make": "/usr/bin/make",
            }.get(name),
        ):
            self.assertEqual(find_make(), "/usr/bin/make")

    def test_missing_make(self):
        with mock.patch.object(run_module.shutil, "which", return_value=None):
            self.assertIsNone(find_make())


class RunMakeTests(unittest.TestCase):
    def test_runs_make_with_silent_flag(self):
        proc = subprocess.CompletedProcess(["gmake"], 0, "", "")
        env = {"PATH": "/bin"}
        with mock.patch.object(
            make_module, "find_make", return_value="/fake/gmake"
        ), mock.patch.object(
            run_module.subprocess, "run", return_value=proc
        ) as run:
            result = run_make(
                "/openwrt", "defconfig", timeout=42, env=env
            )
        self.assertIs(result, proc)
        self.assertEqual(
            run.call_args.args[0], ["/fake/gmake", "-s", "defconfig"]
        )
        self.assertEqual(run.call_args.kwargs["cwd"], "/openwrt")
        self.assertEqual(run.call_args.kwargs["timeout"], 42)
        self.assertEqual(run.call_args.kwargs["env"], env)

    def test_non_silent_forward_stdout_and_no_timeout(self):
        proc = subprocess.CompletedProcess(["make"], 0, "", "")
        with mock.patch.object(
            make_module, "find_make", return_value="/fake/make"
        ), mock.patch.object(
            run_module.subprocess, "run", return_value=proc
        ) as run:
            run_make(
                "/openwrt",
                "download",
                "-j",
                "8",
                timeout=None,
                silent=False,
                forward_stdout=True,
            )
        self.assertEqual(
            run.call_args.args[0],
            ["/fake/make", "download", "-j", "8"],
        )
        self.assertIsNone(run.call_args.kwargs["timeout"])
        self.assertIsNone(run.call_args.kwargs["stdout"])
        self.assertNotIn("capture_output", run.call_args.kwargs)

    def test_default_timeout(self):
        proc = subprocess.CompletedProcess(["make"], 0, "", "")
        with mock.patch.object(
            make_module, "find_make", return_value="/fake/make"
        ), mock.patch.object(
            run_module.subprocess, "run", return_value=proc
        ) as run:
            run_make("/openwrt", "prepare-tmpinfo")
        self.assertEqual(
            run.call_args.kwargs["timeout"], MAKE_TIMEOUT
        )

    def test_missing_make_is_reported_as_127(self):
        with mock.patch.object(
            make_module, "find_make", return_value=None
        ), mock.patch.object(
            run_module.subprocess, "run"
        ) as run:
            result = run_make("/openwrt", "defconfig")
        run.assert_not_called()
        self.assertEqual(result.returncode, 127)
        self.assertIn("GNU make", result.stderr)

    def test_oserror_is_reported_as_127(self):
        with mock.patch.object(
            make_module, "find_make", return_value="/fake/make"
        ), mock.patch.object(
            run_module.subprocess,
            "run",
            side_effect=OSError("cannot execute"),
        ):
            result = run_make("/openwrt", "defconfig")
        self.assertEqual(result.returncode, 127)
        self.assertIn("cannot execute", result.stderr)

    def test_timeout_is_reported_as_124(self):
        with mock.patch.object(
            make_module, "find_make", return_value="/fake/make"
        ), mock.patch.object(
            run_module.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(["make"], 5),
        ):
            result = run_make("/openwrt", "defconfig", timeout=5)
        self.assertEqual(result.returncode, 124)
        self.assertIn("make -s defconfig timed out after 5s", result.stderr)


class GnuMakeEnvTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.make = os.path.join(self.tmp, "gmake")
        with open(self.make, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\nexit 0\n")
        os.chmod(self.make, 0o755)

    def test_prepends_make_shim_to_path(self):
        with mock.patch.object(
            make_module, "find_make", return_value=self.make
        ):
            with gnu_make_env() as env:
                self.assertIsNotNone(env)
                shim = env["PATH"].split(os.pathsep, 1)[0]
                link = os.path.join(shim, "make")
                self.assertEqual(shutil.which("make", path=shim), link)
                self.assertTrue(os.access(link, os.X_OK))
        self.assertFalse(os.path.exists(shim))

    def test_cleans_up_when_caller_raises(self):
        with mock.patch.object(
            make_module, "find_make", return_value=self.make
        ):
            with self.assertRaises(RuntimeError):
                with gnu_make_env() as env:
                    self.assertIsNotNone(env)
                    shim = env["PATH"].split(os.pathsep, 1)[0]
                    raise RuntimeError("boom")
        self.assertFalse(os.path.exists(shim))

    def test_missing_make_yields_none(self):
        with mock.patch.object(make_module, "find_make", return_value=None):
            with gnu_make_env() as env:
                self.assertIsNone(env)


if __name__ == "__main__":
    unittest.main()
