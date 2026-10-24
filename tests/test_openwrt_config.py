import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from lib.build import BUILD_FATAL, BUILD_SUCCESS
from lib.openwrt.config import (
    append_extra_config,
    diff_config,
    make_defconfig,
    prepare_seed_config,
    profile_slug,
    validate_config,
    write_generated_config,
)
from lib.tools import make as make_module
from lib.tools import run as run_module


class TempDirTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "openwrt")
        os.makedirs(self.root)
        self.staging = os.path.join(self.tmp, "config")


class ProfileSlugTests(unittest.TestCase):
    def test_slug(self):
        self.assertEqual(profile_slug("Generic"), "generic")
        self.assertEqual(profile_slug("Airpi AP3000M"), "airpi_ap3000m")
        self.assertEqual(profile_slug(" Acer  Predator W6 "), "acer_predator_w6")
        self.assertEqual(profile_slug("---"), "")


class PrepareSeedTests(TempDirTestCase):
    def _write(self, name: str, content: str = "CONFIG_X=y\n") -> str:
        path = os.path.join(self.staging, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        return path

    def test_single_arbitrary_file_is_moved(self):
        self._write("my-x86-config", "CONFIG_TARGET_x86=y\n")
        result = prepare_seed_config(self.staging, self.root)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        target = os.path.join(self.root, ".config")
        with open(target, "r", encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "CONFIG_TARGET_x86=y\n")
        self.assertFalse(os.path.exists(os.path.join(self.root, "defconfig")))
        self.assertFalse(os.path.exists(self.staging))

    def test_defconfig_is_renamed(self):
        self._write("defconfig")
        result = prepare_seed_config(self.staging, self.root)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertTrue(os.path.isfile(os.path.join(self.root, ".config")))
        self.assertFalse(os.path.exists(self.staging))

    def test_defconfig_wins_over_dot_config(self):
        self._write("defconfig", "CONFIG_FROM_DEFCONFIG=y\n")
        self._write(".config", "CONFIG_FROM_DOT_CONFIG=y\n")
        result = prepare_seed_config(self.staging, self.root)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        with open(os.path.join(self.root, ".config"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "CONFIG_FROM_DEFCONFIG=y\n")
        self.assertFalse(os.path.exists(self.staging))

    def test_multiple_unnamed_files_are_fatal(self):
        self._write("a")
        self._write("b")
        result = prepare_seed_config(self.staging, self.root)
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("multiple files", result.fail_msg)
        self.assertFalse(os.path.exists(os.path.join(self.root, ".config")))

    def test_multiple_defconfigs_are_fatal(self):
        self._write("a/defconfig")
        self._write("b/defconfig")
        result = prepare_seed_config(self.staging, self.root)
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("multiple", result.fail_msg)

    def test_empty_seed_is_fatal(self):
        self._write("defconfig", "")
        result = prepare_seed_config(self.staging, self.root)
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("empty", result.fail_msg)

    def test_missing_staging_is_fatal(self):
        result = prepare_seed_config(self.staging, self.root)
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("does not exist", result.fail_msg)


class GenerateConfigTests(TempDirTestCase):
    def test_generates_target_packages_and_package_config(self):
        result = write_generated_config(
            self.root,
            target="x86",
            subtarget="64",
            profile="Generic",
            packages=[
                ("dropbear", ""),
                ("zlib", "CONFIG_ZLIB_NG_OPTIMIZE=y\n"),
            ],
            seed_required=False,
        )
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        with open(os.path.join(self.root, ".config"), encoding="utf-8") as handle:
            content = handle.read()
        self.assertIn("CONFIG_TARGET_x86=y\n", content)
        self.assertIn("CONFIG_TARGET_x86_64=y\n", content)
        self.assertIn(
            "CONFIG_TARGET_x86_64_DEVICE_generic=y\n", content
        )
        self.assertIn("CONFIG_PACKAGE_dropbear=y\n", content)
        self.assertIn("CONFIG_PACKAGE_zlib=y\n", content)
        self.assertIn("CONFIG_ZLIB_NG_OPTIMIZE=y\n", content)
        self.assertNotIn("CONFIG_PACKAGE_CONFIG_ZLIB", content)

    def test_seed_is_preserved_before_generated_lines(self):
        with open(os.path.join(self.root, ".config"), "w", encoding="utf-8") as handle:
            handle.write("CONFIG_SEED=y\n")
        result = write_generated_config(
            self.root,
            target="x86",
            subtarget="64",
            profile="Generic",
            packages=[("dropbear", "")],
            seed_required=True,
        )
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        with open(os.path.join(self.root, ".config"), encoding="utf-8") as handle:
            content = handle.read()
        self.assertLess(content.index("CONFIG_SEED=y"), content.index("CONFIG_TARGET_x86=y"))

    def test_seed_required_but_missing(self):
        result = write_generated_config(
            self.root,
            target="x86",
            subtarget="64",
            profile="Generic",
            packages=[],
            seed_required=True,
        )
        self.assertEqual(result.result, BUILD_FATAL)

    def test_seed_required_but_empty(self):
        with open(os.path.join(self.root, ".config"), "w", encoding="utf-8") as handle:
            handle.write("")
        result = write_generated_config(
            self.root,
            target="x86",
            subtarget="64",
            profile="Generic",
            packages=[],
            seed_required=True,
        )
        self.assertEqual(result.result, BUILD_FATAL)


class AppendExtraConfigTests(TempDirTestCase):
    def test_appends_verbatim_and_adds_newline(self):
        path = os.path.join(self.root, ".config")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("CONFIG_A=y")
        result = append_extra_config(self.root, "CONFIG_B=y")
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "CONFIG_A=y\nCONFIG_B=y\n")

    def test_empty_extra_is_noop(self):
        path = os.path.join(self.root, ".config")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("CONFIG_A=y\n")
        result = append_extra_config(self.root, "  \n")
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "CONFIG_A=y\n")

    def test_missing_config_is_fatal(self):
        result = append_extra_config(self.root, "CONFIG_B=y")
        self.assertEqual(result.result, BUILD_FATAL)


class MakeDefconfigTests(TempDirTestCase):
    def test_success(self):
        with open(os.path.join(self.root, ".config"), "w", encoding="utf-8") as handle:
            handle.write("CONFIG_TARGET_x86=y\n")
        proc = subprocess.CompletedProcess(["gmake"], 0, "", "")
        with mock.patch.object(
            make_module, "find_make", return_value="/fake/gmake"
        ), mock.patch.object(
            run_module.subprocess, "run", return_value=proc
        ) as run:
            result = make_defconfig(self.root)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertEqual(
            run.call_args.args[0], ["/fake/gmake", "-s", "defconfig"]
        )

    def test_failure_is_fatal(self):
        with open(os.path.join(self.root, ".config"), "w", encoding="utf-8") as handle:
            handle.write("CONFIG_TARGET_x86=y\n")
        proc = subprocess.CompletedProcess(["gmake"], 2, "", "bad config")
        with mock.patch.object(
            make_module, "find_make", return_value="/fake/gmake"
        ), mock.patch.object(
            run_module.subprocess, "run", return_value=proc
        ):
            result = make_defconfig(self.root)
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("bad config", result.fail_msg)

    def test_missing_make_is_fatal(self):
        with mock.patch.object(make_module, "find_make", return_value=None):
            result = make_defconfig(self.root)
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("GNU make", result.fail_msg)


class ValidateConfigTests(TempDirTestCase):
    def _write(self, extra: str = "") -> None:
        content = (
            "CONFIG_TARGET_x86=y\n"
            "CONFIG_TARGET_x86_64=y\n"
            "CONFIG_TARGET_x86_64_DEVICE_generic=y\n"
            "CONFIG_PACKAGE_dropbear=y\n"
            "CONFIG_ZLIB_X=y\n"
            "# CONFIG_FOO is not set\n"
            f"{extra}"
        )
        with open(os.path.join(self.root, ".config"), "w", encoding="utf-8") as handle:
            handle.write(content)

    def test_success(self):
        self._write()
        result = validate_config(
            self.root,
            target="x86",
            subtarget="64",
            profile="Generic",
            packages=[("dropbear", "CONFIG_ZLIB_X=y")],
            extra="# CONFIG_FOO is not set\n",
        )
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)

    def test_missing_package_is_fatal(self):
        self._write()
        result = validate_config(
            self.root,
            target="x86",
            subtarget="64",
            profile="Generic",
            packages=[("dropbear", ""), ("luci", "")],
            extra="",
        )
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("CONFIG_PACKAGE_luci", result.fail_msg)

    def test_missing_target_is_fatal(self):
        with open(os.path.join(self.root, ".config"), "w", encoding="utf-8") as handle:
            handle.write("CONFIG_PACKAGE_dropbear=y\n")
        result = validate_config(
            self.root,
            target="x86",
            subtarget="64",
            profile="Generic",
            packages=[("dropbear", "")],
            extra="",
        )
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("CONFIG_TARGET_x86", result.fail_msg)

    def test_extra_value_mismatch_is_fatal(self):
        self._write()
        result = validate_config(
            self.root,
            target="x86",
            subtarget="64",
            profile="Generic",
            packages=[("dropbear", "")],
            extra="CONFIG_ZLIB_X=n\n",
        )
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("CONFIG_ZLIB_X", result.fail_msg)

    def test_expected_off_accepts_missing(self):
        with open(os.path.join(self.root, ".config"), "w", encoding="utf-8") as handle:
            handle.write(
                "CONFIG_TARGET_x86=y\n"
                "CONFIG_TARGET_x86_64=y\n"
                "CONFIG_TARGET_x86_64_DEVICE_generic=y\n"
                "CONFIG_PACKAGE_dropbear=y\n"
            )
        result = validate_config(
            self.root,
            target="x86",
            subtarget="64",
            profile="Generic",
            packages=[("dropbear", "")],
            extra="# CONFIG_FOO is not set\n",
        )
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)

    def test_missing_config_is_fatal(self):
        result = validate_config(
            self.root,
            target="x86",
            subtarget="64",
            profile="Generic",
            packages=[],
            extra="",
        )
        self.assertEqual(result.result, BUILD_FATAL)


class DiffConfigTests(TempDirTestCase):
    def _write_script(self) -> None:
        os.makedirs(os.path.join(self.root, "scripts"))
        path = os.path.join(self.root, "scripts", "diffconfig.sh")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\n")
        os.chmod(path, 0o755)

    def test_writes_script_output(self):
        self._write_script()
        proc = subprocess.CompletedProcess(["diffconfig"], 0, "CONFIG_X=y\n", "")
        output = os.path.join(self.tmp, "config.diff")
        with mock.patch.object(
            make_module, "find_make", return_value="/fake/gmake"
        ), mock.patch.object(
            run_module.subprocess, "run", return_value=proc
        ):
            result = diff_config(self.root, output)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        with open(output, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "CONFIG_X=y\n")

    def test_missing_script_is_fatal(self):
        result = diff_config(self.root, os.path.join(self.tmp, "config.diff"))
        self.assertEqual(result.result, BUILD_FATAL)

    def test_missing_make_is_fatal(self):
        self._write_script()
        with mock.patch.object(make_module, "find_make", return_value=None):
            result = diff_config(
                self.root, os.path.join(self.tmp, "config.diff")
            )
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("GNU make", result.fail_msg)

    def test_script_failure_is_fatal(self):
        self._write_script()
        proc = subprocess.CompletedProcess(["diffconfig"], 1, "", "boom")
        with mock.patch.object(
            make_module, "find_make", return_value="/fake/gmake"
        ), mock.patch.object(
            run_module.subprocess, "run", return_value=proc
        ):
            result = diff_config(self.root, os.path.join(self.tmp, "config.diff"))
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("boom", result.fail_msg)


if __name__ == "__main__":
    unittest.main()
