import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from lib.build import (
    BUILD_FATAL,
    BUILD_SUCCESS,
    BuildCtx,
    ConditionalSteps,
)
from lib.executor import execute, execute_steps
from lib.openwrt import (
    Feed,
    OpenWrt,
    OpenWrtPackage,
    PackageEntry,
    PackageIndex,
    validate_packages,
)
from lib.package import PackageSourceCode

from tests.helpers import write_packageinfo


def make_openwrt(packages, feeds=(), config=None, extraConfig=""):
    src = PackageSourceCode().fetchFromGithub(
        owner="openwrt", repo="openwrt", dest="openwrt", rev="deadbeef"
    )
    return OpenWrt(
        src,
        target="x86",
        subtarget="64",
        profile="Generic",
        config=config,
        extraConfig=extraConfig,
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

    def test_build_target_names_and_composition(self):
        firmware = make_openwrt([])
        self.assertEqual(
            [target.target_name for target in firmware.buildtarget],
            ["准备源码", "更新/安装Feeds", "配置", "编译"],
        )
        config_target = firmware.getBuildTarget("配置")
        self.assertEqual(
            config_target.target_steps[:2],
            ["准备源码", "更新/安装Feeds"],
        )
        for name in (
            "生成配置",
            "make defconfig",
            "校验配置",
            "生成配置Diff",
        ):
            self.assertIn(name, config_target.target_steps)
        self.assertEqual(
            firmware.getBuildTarget("编译").target_steps,
            ["配置"],
        )
        self.assertEqual(
            firmware.default_buildtarget().target_name,
            "编译",
        )

    def test_dry_run_shows_target_hierarchy(self):
        hello = self._local_package("hello")
        firmware = make_openwrt(
            ["dropbear", OpenWrtPackage("hello", path=hello)],
            feeds=[Feed("luci", "https://example.com/luci.git")],
        )
        output = io.StringIO()
        with redirect_stdout(output):
            code = execute(firmware, BuildCtx(self.tmp, dry_run=True))
        self.assertEqual(code, BUILD_SUCCESS)
        text = output.getvalue()
        lines = text.splitlines()
        self.assertTrue(
            lines[0].startswith(
                "dry-run: target 编译 (4 targets, "
            )
        )
        self.assertTrue(lines[1].startswith("build dir: "))
        self.assertIn("target 编译", lines)
        self.assertIn("└─ target 配置", lines)
        self.assertIn("   ├─ target 准备源码", lines)
        self.assertIn("   ├─ target 更新/安装Feeds", lines)
        self.assertIn("   │  ├─ 获取源码", lines)
        self.assertIn("   │  └─ 校验目标", lines)
        self.assertIn("cwd:", text)
        self.assertIn("would prepare package hello", text)
        self.assertNotIn("(build_dir=", text)
        self.assertNotIn("\x1b[", text)
        self.assertFalse(
            os.path.exists(os.path.join(self.tmp, "src"))
        )

    def test_dry_run_marks_empty_target(self):
        firmware = make_openwrt([])
        output = io.StringIO()
        with redirect_stdout(output):
            code = execute(
                firmware, BuildCtx(self.tmp, dry_run=True), "配置"
            )
        self.assertEqual(code, BUILD_SUCCESS)
        lines = output.getvalue().splitlines()
        self.assertIn(
            "├─ target 更新/安装Feeds  (no enabled steps)", lines
        )

    def test_source_target_skips_empty_conditions(self):
        firmware = make_openwrt([])
        descriptions = [
            step.description
            for step in firmware.getSteps(["准备源码"])
        ]
        self.assertEqual(len(descriptions), 2)
        self.assertTrue(descriptions[0].startswith("git fetch"))
        self.assertEqual(descriptions[1], "verify target x86/64")
        self.assertEqual(firmware.getSteps(["更新/安装Feeds"]), [])

    def test_feeds_target_conditions(self):
        firmware = make_openwrt(
            [],
            feeds=[Feed("luci", "https://example.com/luci.git")],
        )
        descriptions = [
            step.description
            for step in firmware.getSteps(["更新/安装Feeds"])
        ]
        self.assertEqual(
            descriptions,
            [
                "write feeds.conf",
                "feeds update -a",
                "verify pinned feed commits",
            ],
        )
        self.assertTrue(firmware.needs_feeds())
        self.assertTrue(firmware.has_feeds())
        self.assertFalse(firmware.has_feed_packages())
        self.assertFalse(firmware.has_packages())

    def test_local_package_conditions(self):
        hello = self._local_package("hello")
        firmware = make_openwrt(
            [OpenWrtPackage("hello", path=hello)]
        )
        descriptions = [
            step.description
            for step in firmware.getSteps(["更新/安装Feeds"])
        ]
        self.assertIn("check package target hello", descriptions)
        self.assertIn("prepare package hello", descriptions)
        self.assertIn("make -s prepare-tmpinfo", descriptions)
        self.assertIn("validate packages", descriptions)
        self.assertNotIn("write feeds.conf", descriptions)
        self.assertFalse(firmware.needs_feeds())
        self.assertTrue(firmware.has_normal_local_packages())
        self.assertTrue(firmware.has_packages())

    def test_override_package_conditions(self):
        override = self._local_package("override")
        firmware = make_openwrt(
            [
                OpenWrtPackage(
                    "override", path=override, override=True
                )
            ]
        )
        source = [
            step.description
            for step in firmware.getSteps(["准备源码"])
        ]
        self.assertIn("stage local override override", source)

        feed_steps = [
            step.description
            for step in firmware.getSteps(["更新/安装Feeds"])
        ]
        self.assertIn("write feeds.conf", feed_steps)
        self.assertIn("feeds update -a", feed_steps)
        self.assertIn(
            "feeds install -f -p openwrt_local", feed_steps
        )
        self.assertIn("make -s prepare-tmpinfo", feed_steps)
        self.assertIn("validate packages", feed_steps)
        self.assertNotIn("verify pinned feed commits", feed_steps)
        self.assertNotIn("feeds install declared packages", feed_steps)
        self.assertNotIn("check package target override", feed_steps)
        self.assertTrue(firmware.has_overrides())
        self.assertTrue(firmware.needs_feeds())
        self.assertFalse(firmware.has_normal_local_packages())

    def test_config_target_condition(self):
        config = PackageSourceCode().copyFiles(
            source=self._seed_config(), dest=""
        )
        firmware = make_openwrt([], config=config)
        self.assertTrue(firmware.has_config())
        self.assertIn(
            "prepare config",
            [
                step.description
                for step in firmware.getSteps(["准备源码"])
            ],
        )

        without = make_openwrt([])
        self.assertFalse(without.has_config())
        self.assertNotIn(
            "prepare config",
            [
                step.description
                for step in without.getSteps(["准备源码"])
            ],
        )

    def test_condition_groups_are_visible(self):
        firmware = make_openwrt(
            ["dropbear"],
            feeds=[Feed("luci", "https://example.com/luci.git")],
        )
        target = firmware.getBuildTarget("更新/安装Feeds")
        groups = [
            entry
            for entry in target.target_steps
            if isinstance(entry, ConditionalSteps)
        ]
        self.assertTrue(groups)
        self.assertEqual(
            groups[0].steps, ["写入Feeds配置", "更新Feeds"]
        )
        self.assertEqual(
            groups[0].when.__func__.__name__, "needs_feeds"
        )

    def test_config_and_compile_expand_to_same_steps(self):
        hello = self._local_package("hello")
        firmware = make_openwrt(
            ["dropbear", OpenWrtPackage("hello", path=hello)],
            feeds=[Feed("luci", "https://example.com/luci.git")],
        )
        config = [
            step.description
            for step in firmware.getSteps(["配置"])
        ]
        compile_steps = [
            step.description
            for step in firmware.getSteps(["编译"])
        ]
        self.assertEqual(config, compile_steps)
        self.assertEqual(
            config,
            [step.description for step in firmware.getActions()],
        )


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

    def test_config_step_scope_is_staging_dir(self):
        config = PackageSourceCode().copyFiles(
            source=self._seed_config(), dest=""
        )
        firmware = make_openwrt([], config=config)
        step = self._config_step(firmware)
        self.assertEqual(
            step.scope(BuildCtx(self.tmp)),
            os.path.join(self.tmp, "config"),
        )

    def test_config_actions_run_in_staging_dir(self):
        config = PackageSourceCode().copyFiles(
            source=self._seed_config(), dest=""
        )
        firmware = make_openwrt([], config=config)
        result = execute_steps([self._config_step(firmware)], BuildCtx(self.tmp))
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        target = os.path.join(self.tmp, "config", "seed.defconfig")
        self.assertTrue(os.path.isfile(target))
        self.assertFalse(
            os.path.exists(
                os.path.join(self.tmp, "src", "openwrt", "seed.defconfig")
            )
        )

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

    def _action(self, firmware, description: str):
        for step in firmware.getActions():
            if step.description == description:
                return step
        raise AssertionError(f"step {description!r} is missing")

    def test_install_preflight_reports_all_problems_before_install(self):
        firmware = make_openwrt(
            [OpenWrtPackage.from_feed("luci", ["luci", "missing"])],
            feeds=[Feed("luci", "https://example.com/luci.git")],
        )
        step = self._action(firmware, "feeds install declared packages")
        fake = mock.Mock()
        fake.check_install.return_value = [
            "feed 'luci': package 'missing' is not present"
        ]
        with mock.patch.object(firmware, "_feeds", return_value=fake):
            result = step(BuildCtx(self.tmp))
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("missing", result.fail_msg)
        fake.install.assert_not_called()

    def test_config_generation_uses_concrete_provider_name(self):
        firmware = make_openwrt(
            [OpenWrtPackage("wget", feed="packages")],
            feeds=[Feed("packages", "https://example.com/packages.git")],
        )
        index = PackageIndex()
        index._append(
            PackageEntry(
                name="wget-ssl",
                source_makefile="feeds/packages/net/wget/Makefile",
                feed="packages",
                provides=("wget",),
            )
        )
        fake = mock.Mock()
        fake.packageinfo.return_value = index
        step = self._action(firmware, "generate .config")
        with mock.patch.object(firmware, "_feeds", return_value=fake):
            result = step(BuildCtx(self.tmp))
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        path = os.path.join(self.tmp, "src", "openwrt", ".config")
        with open(path, encoding="utf-8") as handle:
            content = handle.read()
        self.assertIn("CONFIG_PACKAGE_wget-ssl=y", content)
        self.assertNotIn("CONFIG_PACKAGE_wget=y", content)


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

    def test_virtual_feed_package_is_valid(self):
        firmware = make_openwrt(
            [OpenWrtPackage("wget", feed="packages")],
            feeds=[Feed("packages", "https://example.com/packages.git")],
        )
        path = os.path.join(self.root, "tmp", ".packageinfo")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(
                "Source-Makefile: package/feeds/packages/wget/Makefile\n"
                "\n"
                "Package: wget-ssl\n"
                "Provides: @wget-ssl-any wget @wget-any\n"
                "\n"
                "@@\n"
            )
        result = validate_packages(firmware, self.root, self.tmp)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)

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
