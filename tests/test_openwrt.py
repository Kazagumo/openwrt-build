import os
import shutil
import tempfile
import unittest

from lib.build import BUILD_FATAL, BUILD_SUCCESS, BuildCtx
from lib.executor import execute_steps
from lib.openwrt import (
    Feed,
    OpenWrt,
    OpenWrtPackage,
    validate_packages,
)
from lib.package import PackageSourceCode

from tests.helpers import write_packageinfo


def make_openwrt(packages, feeds=(), config=None):
    src = PackageSourceCode().fetchFromGithub(
        owner="openwrt", repo="openwrt", dest="openwrt", rev="deadbeef"
    )
    return OpenWrt(
        src,
        target="x86",
        subtarget="64",
        profile="Generic",
        config=config,
        feeds=feeds,
        packages=packages,
    )


class OpenWrtDeclarationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _local_package(self, name: str) -> str:
        path = os.path.join(self.tmp, name)
        os.makedirs(path, exist_ok=True)
        with open(os.path.join(path, "Makefile"), "w", encoding="utf-8") as handle:
            handle.write("include $(TOPDIR)/rules.mk\n")
        return path

    def _seed_config(self) -> str:
        path = os.path.join(self.tmp, "seed.defconfig")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("CONFIG_TARGET_x86=y\n")
        return path

    def _config_step(self, firmware: OpenWrt):
        for step in firmware.getActions():
            if step.description == "prepare config":
                return step
        raise AssertionError("config step is missing")

    def test_no_config_step_without_source(self):
        firmware = make_openwrt([])
        self.assertIsNone(firmware.config)
        descriptions = [step.description for step in firmware.getActions()]
        self.assertNotIn("prepare config", descriptions)

    def test_config_step_is_ordered_after_layout_and_before_feeds(self):
        config = PackageSourceCode().copyFiles(
            source=self._seed_config(), dest=""
        )
        firmware = make_openwrt(
            [],
            feeds=[Feed("luci", "https://example.com/luci.git")],
            config=config,
        )
        self.assertIs(firmware.config, config)
        descriptions = [step.description for step in firmware.getActions()]
        layout = descriptions.index("verify target x86/64")
        prepare = descriptions.index("prepare config")
        write = descriptions.index("write feeds.conf")
        self.assertLess(layout, prepare)
        self.assertLess(prepare, write)
        self.assertEqual(
            [step.description for step in self._config_step(firmware).children],
            [step.description for step in config.getActions()],
        )

    def test_config_step_scope_is_openwrt_root(self):
        config = PackageSourceCode().copyFiles(
            source=self._seed_config(), dest=""
        )
        firmware = make_openwrt([], config=config)
        step = self._config_step(firmware)
        self.assertEqual(
            step.scope(BuildCtx(self.tmp)),
            os.path.join(self.tmp, "src", "openwrt"),
        )

    def test_config_actions_run_in_openwrt_root(self):
        config = PackageSourceCode().copyFiles(
            source=self._seed_config(), dest=""
        )
        firmware = make_openwrt([], config=config)
        result = execute_steps([self._config_step(firmware)], BuildCtx(self.tmp))
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        target = os.path.join(
            self.tmp, "src", "openwrt", "seed.defconfig"
        )
        self.assertTrue(os.path.isfile(target))

    def test_config_must_be_package_source_code(self):
        with self.assertRaises(TypeError):
            make_openwrt([], config="not-a-source")

    def test_config_source_without_actions_is_rejected(self):
        with self.assertRaises(ValueError):
            make_openwrt([], config=PackageSourceCode())

    def test_flatten_groups_strings_and_packages(self):
        hello = self._local_package("hello")
        firmware = make_openwrt(
            [
                "dropbear",
                OpenWrtPackage.from_feed("luci", ["luci", "luci-ssl"]),
                OpenWrtPackage("hello", path=hello),
            ],
            feeds=[Feed("luci", "https://example.com/luci.git")],
        )
        self.assertEqual(
            [pkg.name for pkg in firmware.packages],
            ["dropbear", "luci", "luci-ssl", "hello"],
        )
        self.assertEqual([pkg.name for pkg in firmware.feed_packages()], ["luci", "luci-ssl"])
        self.assertEqual([pkg.name for pkg in firmware.local_packages()], ["hello"])

    def test_duplicate_names_rejected(self):
        with self.assertRaises(ValueError):
            make_openwrt(["dropbear", "dropbear"])

    def test_feed_must_be_declared(self):
        with self.assertRaises(ValueError):
            make_openwrt(
                [OpenWrtPackage("luci", feed="luci")],
                feeds=[Feed("packages", "https://example.com/packages.git")],
            )

    def test_action_order(self):
        hello = self._local_package("hello")
        override = self._local_package("override")
        firmware = make_openwrt(
            [
                "dropbear",
                OpenWrtPackage.from_feed("luci", ["luci", "luci-ssl"]),
                OpenWrtPackage("hello", path=hello),
                OpenWrtPackage("override", path=override, override=True),
            ],
            feeds=[
                Feed("packages", "https://example.com/packages.git"),
                Feed("luci", "https://example.com/luci.git"),
            ],
        )
        descriptions = [step.description for step in firmware.getActions()]
        expected_order = [
            "stage local override override",
            "write feeds.conf",
            "feeds update -a",
            "verify pinned feed commits",
            "feeds install declared packages",
            "feeds install -f -p openwrt_local",
            "check package target hello",
            "prepare package hello",
            "make -s prepare-tmpinfo",
            "validate packages",
        ]
        positions = [descriptions.index(desc) for desc in expected_order]
        self.assertEqual(positions, sorted(positions))
        self.assertTrue(descriptions[0].startswith("git fetch"))

    def test_local_package_scopes(self):
        from lib.build import BuildCtx

        hello = self._local_package("hello")
        override = self._local_package("override")
        firmware = make_openwrt(
            [
                OpenWrtPackage("hello", path=hello),
                OpenWrtPackage("override", path=override, override=True),
            ]
        )
        ctx = BuildCtx(self.tmp)
        steps = {step.description: step for step in firmware.getActions()}
        self.assertTrue(
            steps["prepare package hello"].scope(ctx).endswith(
                os.path.join("openwrt", "package", "hello")
            )
        )
        self.assertTrue(
            steps["stage local override override"].scope(ctx).endswith(
                os.path.join("local-feeds", "override")
            )
        )


class TargetLayoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "src", "openwrt")
        os.makedirs(self.root)

    def _firmware(self, target: str = "x86", subtarget: str = "64") -> OpenWrt:
        return OpenWrt(
            PackageSourceCode().fetchFromGithub(owner="openwrt", repo="openwrt"),
            target=target,
            subtarget=subtarget,
            profile="Generic",
        )

    def _layout_step(self, firmware: OpenWrt):
        for step in firmware.getActions():
            if step.description.startswith("verify target"):
                return step
        raise AssertionError("layout step is missing")

    def _write_subtarget(self, target="x86", subtarget="64", *, target_mk=True):
        path = os.path.join(self.root, "target", "linux", target, subtarget)
        os.makedirs(path, exist_ok=True)
        if target_mk:
            with open(os.path.join(path, "target.mk"), "w", encoding="utf-8") as handle:
                handle.write("ARCH:=x86_64\n")

    def test_subtarget_is_recognized_by_target_mk(self):
        self._write_subtarget()
        result = self._layout_step(self._firmware())(BuildCtx(self.tmp))
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)

    def test_missing_target_mk_is_fatal(self):
        self._write_subtarget(target_mk=False)
        result = self._layout_step(self._firmware())(BuildCtx(self.tmp))
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("target.mk", result.fail_msg)
        self.assertIn("x86/64", result.fail_msg)

    def test_unknown_target_is_fatal(self):
        result = self._layout_step(self._firmware(target="nope"))(
            BuildCtx(self.tmp)
        )
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("unknown OpenWrt target", result.fail_msg)

    def test_unknown_subtarget_is_fatal(self):
        self._write_subtarget()
        result = self._layout_step(self._firmware(subtarget="mips"))(
            BuildCtx(self.tmp)
        )
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("unknown OpenWrt subtarget", result.fail_msg)
        self.assertIn("x86/mips", result.fail_msg)


class ValidatePackagesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "openwrt")
        os.makedirs(os.path.join(self.root, "tmp"))
        self.hello = os.path.join(self.tmp, "hello")
        os.makedirs(self.hello)
        self.override = os.path.join(self.tmp, "override")
        os.makedirs(self.override)

    def _write(self, blocks):
        write_packageinfo(os.path.join(self.root, "tmp", ".packageinfo"), blocks)

    def _firmware(self):
        return make_openwrt(
            [
                "dropbear",
                OpenWrtPackage("luci", feed="luci"),
                OpenWrtPackage("hello", path=self.hello),
                OpenWrtPackage("override", path=self.override, override=True),
            ],
            feeds=[Feed("luci", "https://example.com/luci.git")],
        )

    def test_valid_index(self):
        self._write(
            [
                ("package/network/services/dropbear/Makefile", ["dropbear"]),
                ("package/feeds/luci/collections/luci/Makefile", ["luci"]),
                ("package/hello/Makefile", ["hello"]),
                (
                    "package/feeds/openwrt_local/override/Makefile",
                    ["override"],
                ),
            ]
        )
        result = validate_packages(self._firmware(), self.root, self.tmp)
        self.assertEqual(result.result, 0, result.fail_msg)

    def test_local_source_mismatch(self):
        self._write(
            [
                ("package/network/services/dropbear/Makefile", ["dropbear"]),
                ("package/feeds/luci/collections/luci/Makefile", ["luci"]),
                ("package/feeds/openwrt_local/hello/Makefile", ["hello"]),
                (
                    "package/feeds/openwrt_local/override/Makefile",
                    ["override"],
                ),
            ]
        )
        result = validate_packages(self._firmware(), self.root, self.tmp)
        self.assertEqual(result.result, 3)
        self.assertIn("package/hello/Makefile", result.fail_msg)

    def test_feed_source_mismatch(self):
        self._write(
            [
                ("package/network/services/dropbear/Makefile", ["dropbear"]),
                ("package/network/services/luci/Makefile", ["luci"]),
                ("package/hello/Makefile", ["hello"]),
                (
                    "package/feeds/openwrt_local/override/Makefile",
                    ["override"],
                ),
            ]
        )
        result = validate_packages(self._firmware(), self.root, self.tmp)
        self.assertEqual(result.result, 3)
        self.assertIn("not to feed 'luci'", result.fail_msg)

    def test_duplicate_names_are_fatal(self):
        self._write(
            [
                ("package/network/services/dropbear/Makefile", ["dropbear"]),
                ("package/feeds/luci/collections/luci/Makefile", ["luci"]),
                ("package/hello/Makefile", ["hello"]),
                ("package/feeds/openwrt_local/hello/Makefile", ["hello"]),
                (
                    "package/feeds/openwrt_local/override/Makefile",
                    ["override"],
                ),
            ]
        )
        result = validate_packages(self._firmware(), self.root, self.tmp)
        self.assertEqual(result.result, 3)
        self.assertIn("duplicate package names", result.fail_msg)

    def test_missing_package(self):
        self._write(
            [
                ("package/hello/Makefile", ["hello"]),
                (
                    "package/feeds/openwrt_local/override/Makefile",
                    ["override"],
                ),
            ]
        )
        result = validate_packages(self._firmware(), self.root, self.tmp)
        self.assertEqual(result.result, 3)
        self.assertIn("dropbear", result.fail_msg)

    def test_missing_packageinfo(self):
        result = validate_packages(self._firmware(), self.root, self.tmp)
        self.assertEqual(result.result, 3)


if __name__ == "__main__":
    unittest.main()
