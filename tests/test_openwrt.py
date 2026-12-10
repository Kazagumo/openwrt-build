import io
import os
import shutil
import subprocess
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
from lib.openwrt import target as target_module
from lib.openwrt import (
    Feed,
    OpenWrt,
    OpenWrtPackage,
    PackageEntry,
    PackageIndex,
    validate_packages,
)
from lib.package import PackageSourceCode
from lib.tools import make as make_tools

from tests.helpers import write_packageinfo


def make_openwrt(
    packages, feeds=(), config=None, extraConfig="", output=""
):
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
        output=output,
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
        for name in (
            "生成配置",
            "make defconfig",
            "校验配置",
            "生成配置Diff",
        ):
            self.assertIn(name, config_target.target_steps)
        compile_target = firmware.getBuildTarget("编译")
        entries = compile_target.target_steps
        self.assertEqual(entries[:3], ["准备源码", "更新/安装Feeds", "配置"])
        toolchain = entries[3]
        self.assertIsInstance(toolchain, ConditionalSteps)
        self.assertEqual(toolchain.steps, ["准备构建工具链"])
        self.assertEqual(entries[4:6], ["下载源码包", "编译固件"])
        self.assertIsInstance(entries[6], ConditionalSteps)
        self.assertEqual(
            firmware.default_buildtarget().target_name,
            "编译",
        )

    def _build_env(self):
        class FakeEnv:
            def __init__(self):
                self.prepared = 0

            def prepare(self, ctx):
                self.prepared += 1
                return BUILD_SUCCESS

            def env(self, ctx):
                return {"HONK_ENV": "1", "PATH": "/opt/honk/bin"}

        return FakeEnv()

    def _firmware_with_env(self, build_env):
        return OpenWrt(
            PackageSourceCode().fetchFromGithub(
                owner="openwrt", repo="openwrt", dest="openwrt",
                rev="deadbeef",
            ),
            target="x86",
            subtarget="64",
            profile="Generic",
            buildEnv=build_env,
        )

    def test_build_env_requires_prepare_and_env(self):
        with self.assertRaises(TypeError):
            self._firmware_with_env(object())

    def test_build_env_step_runs_before_download(self):
        env = self._build_env()
        firmware = self._firmware_with_env(env)
        self.assertTrue(firmware.has_build_env())

        plan = firmware.getBuildPlan(["编译"])
        descriptions = [
            step.description
            for entry in plan
            for step in entry.iter_steps()
        ]
        self.assertIn("prepare build toolchain", descriptions)
        self.assertLess(
            descriptions.index("prepare build toolchain"),
            descriptions.index(f"make download -j {firmware.jobs}"),
        )

    def test_make_receives_build_env(self):
        env = self._build_env()
        firmware = self._firmware_with_env(env)
        ctx = BuildCtx(self.tmp)

        captured = {}

        def fake_run_make(root, *args, **kwargs):
            captured["env"] = kwargs.get("env")
            return subprocess.CompletedProcess(["make"], 0, "", "")

        with mock.patch.object(
            target_module.make_tools, "run_make", fake_run_make
        ):
            result = firmware._run_make_step(ctx, "make test", "test")

        self.assertEqual(result.result, BUILD_SUCCESS)
        self.assertEqual(captured["env"]["HONK_ENV"], "1")

    def test_no_build_env_keeps_make_env_none(self):
        firmware = make_openwrt([])
        self.assertFalse(firmware.has_build_env())
        ctx = BuildCtx(self.tmp)
        captured = {}

        def fake_run_make(root, *args, **kwargs):
            captured["env"] = kwargs.get("env")
            return subprocess.CompletedProcess(["make"], 0, "", "")

        with mock.patch.object(
            target_module.make_tools, "run_make", fake_run_make
        ):
            firmware._run_make_step(ctx, "make test", "test")
        self.assertIsNone(captured["env"])

    def test_feed_source_steps_are_scoped_to_the_checkout(self):
        mods = os.path.join(self.tmp, "feed-mods")
        os.makedirs(mods)
        with open(
            os.path.join(mods, "local.conf"), "w", encoding="utf-8"
        ) as handle:
            handle.write("x\n")

        firmware = make_openwrt(
            [],
            feeds=(
                Feed(
                    "luci",
                    "https://example.com/luci.git",
                    src=PackageSourceCode().copyFiles(mods, dest=""),
                ),
                Feed("packages", "https://example.com/packages.git"),
            ),
        )
        self.assertTrue(firmware.has_feed_sources())

        plan = firmware.getBuildPlan(["更新/安装Feeds"])
        steps = [step for entry in plan for step in entry.iter_steps()]
        descriptions = [step.description for step in steps]
        self.assertIn("feeds update -a", descriptions)
        source_step = next(
            step for step in steps if step.description.startswith("feed luci:")
        )
        self.assertLess(
            descriptions.index("feeds update -a"),
            descriptions.index(source_step.description),
        )
        self.assertLess(
            descriptions.index(source_step.description),
            descriptions.index("verify pinned feed commits"),
        )

        # The scope resolves lazily, so the plan does not need the checkout.
        ctx = BuildCtx(self.tmp)
        self.assertEqual(
            source_step.scope(ctx),
            os.path.join(
                self.tmp, "src", "openwrt", "feeds", "luci"
            ),
        )

    def test_no_feed_sources_means_no_step(self):
        firmware = make_openwrt(
            [],
            feeds=(Feed("luci", "https://example.com/luci.git"),),
        )
        self.assertFalse(firmware.has_feed_sources())
        plan = firmware.getBuildPlan(["更新/安装Feeds"])
        descriptions = [
            step.description
            for entry in plan
            for step in entry.iter_steps()
        ]
        self.assertFalse(
            [text for text in descriptions if text.startswith("feed ")]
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
        self.assertIn("├─ target 配置", lines)
        self.assertIn("├─ target 准备源码", lines)
        self.assertIn("├─ target 更新/安装Feeds", lines)
        self.assertIn("│  ├─ 获取源码", lines)
        self.assertIn("│  └─ 校验目标", lines)
        self.assertIn("├─ 下载源码包", lines)
        self.assertIn("└─ 编译固件", lines)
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
                firmware, BuildCtx(self.tmp, dry_run=True), "更新/安装Feeds"
            )
        self.assertEqual(code, BUILD_SUCCESS)
        lines = output.getvalue().splitlines()
        self.assertIn(
            "target 更新/安装Feeds  (no enabled steps)", lines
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
        config_start = compile_steps.index("generate .config")
        self.assertEqual(
            compile_steps[config_start : config_start + len(config)],
            config,
        )
        self.assertIn(
            f"make download -j {firmware.jobs}", compile_steps
        )
        self.assertIn(f"make -j {firmware.jobs}", compile_steps)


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

    def test_make_commands_use_all_cores_and_forward_stdout(self):
        firmware = make_openwrt([])
        ctx = BuildCtx(self.tmp)
        proc = subprocess.CompletedProcess(["make"], 0, "", "")
        with mock.patch.object(
            make_tools, "run_make", return_value=proc
        ) as run_make:
            download = firmware.getSteps(["下载源码包"])[0]
            compile_step = firmware.getSteps(["编译固件"])[0]
            self.assertEqual(
                download(ctx).result, BUILD_SUCCESS
            )
            self.assertEqual(
                compile_step(ctx).result, BUILD_SUCCESS
            )

        root = os.path.join(self.tmp, "src", "openwrt")
        self.assertEqual(
            run_make.call_args_list[0].args,
            (root, "download", "-j", str(firmware.jobs)),
        )
        self.assertEqual(
            run_make.call_args_list[1].args,
            (root, "-j", str(firmware.jobs)),
        )
        for call in run_make.call_args_list:
            self.assertTrue(call.kwargs["forward_stdout"])
            self.assertFalse(call.kwargs["silent"])
            self.assertIsNone(call.kwargs["timeout"])

    def test_output_symlink_points_to_openwrt_bin(self):
        root = os.path.join(self.tmp, "src", "openwrt")
        bin_dir = os.path.join(root, "bin")
        os.makedirs(bin_dir)
        output = os.path.join(self.tmp, "artifacts")
        firmware = make_openwrt([], output=output)

        step = firmware.getSteps(["链接输出"])[0]
        result = step(BuildCtx(self.tmp))
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        link = os.path.join(output, "bin")
        self.assertTrue(os.path.islink(link))
        self.assertEqual(os.readlink(link), bin_dir)

    def test_output_directory_is_not_overwritten(self):
        root = os.path.join(self.tmp, "src", "openwrt")
        os.makedirs(os.path.join(root, "bin"))
        output = os.path.join(self.tmp, "artifacts")
        os.makedirs(os.path.join(output, "bin"))
        firmware = make_openwrt([], output=output)

        step = firmware.getSteps(["链接输出"])[0]
        result = step(BuildCtx(self.tmp))
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("existing directory", result.fail_msg)

    def test_package_output_is_inherited(self):
        output = os.path.join(self.tmp, "artifacts")
        firmware = make_openwrt(
            [OpenWrtPackage("hello", output=output)]
        )
        self.assertEqual(firmware.output, output)

    def test_conflicting_outputs_are_rejected(self):
        first = os.path.join(self.tmp, "first")
        second = os.path.join(self.tmp, "second")
        with self.assertRaises(ValueError):
            make_openwrt(
                [
                    OpenWrtPackage("hello", output=first),
                    OpenWrtPackage("world", output=second),
                ]
            )
        with self.assertRaises(ValueError):
            make_openwrt(
                [OpenWrtPackage("hello", output=first)],
                output=second,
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
