import io
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from unittest import mock

from lib.build import (
    BUILD_FATAL,
    BuildCtx,
    BUILD_SUCCESS,
    BuildPlanStep,
    BuildPlanTarget,
    BuildResult,
    BuildTarget,
    ConditionalSteps,
    Step,
    build_step,
)
from lib.package import Package, PackageSourceCode
from lib.tools import download as download_module

from tests.helpers import make_repo


class FakeDownloader:
    name = "fake"
    path = "/fake"

    def __init__(self, content: bytes = b"payload") -> None:
        self.content = content

    def download(self, url: str, dest: str) -> subprocess.CompletedProcess[str]:
        with open(dest, "wb") as handle:
            handle.write(self.content)
        return subprocess.CompletedProcess([url], 0, "", "")


def zip_payload(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for name, content in files.items():
            bundle.writestr(name, content)
    return buffer.getvalue()


def tar_payload(files: dict[str, str], mode: str = "w:gz") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode=mode) as bundle:
        for name, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class PackageSourceCodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_github_url_and_dest(self):
        source = PackageSourceCode().fetchFromGithub(
            owner="openwrt", repo="openwrt", dest="openwrt", rev="abc"
        )
        self.assertEqual(source.getDest(), "openwrt")
        actions = source.getActions()
        self.assertEqual(len(actions), 1)
        self.assertIn("https://github.com/openwrt/openwrt.git", actions[0].description)
        self.assertIn("abc", actions[0].description)

    def test_dest_defaults_to_repo_name(self):
        source = PackageSourceCode().fetchFromGit("https://example.com/x.git")
        self.assertEqual(source.getDest(), "x")

    def test_github_dest_defaults_to_repo_name(self):
        source = PackageSourceCode().fetchFromGithub(
            owner="openwrt", repo="openwrt", rev="abc"
        )
        self.assertEqual(source.getDest(), "openwrt")
        self.assertIn("-> openwrt", source.getActions()[0].description)

    def test_dest_derivation_matches_git_clone(self):
        cases = {
            "https://example.com/x.git": "x",
            "https://example.com/x": "x",
            "https://example.com/owner/x.git/": "x",
            "git@github.com:openwrt/openwrt.git": "openwrt",
            "git@example.com:x.git": "x",
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(
                    PackageSourceCode().fetchFromGit(url).getDest(), expected
                )

    def test_explicit_dest_wins_over_repo_name(self):
        source = PackageSourceCode().fetchFromGit(
            "https://example.com/x.git", dest="pkg"
        )
        self.assertEqual(source.getDest(), "pkg")

    def test_underivable_dest_is_rejected(self):
        for url in ("https://example.com/.git", "git@example.com:.git"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    PackageSourceCode().fetchFromGit(url)

    def test_dest_validation(self):
        for bad in ("/abs", "..", "../x", "-option"):
            with self.assertRaises(ValueError, msg=bad):
                PackageSourceCode().fetchFromGit("https://example.com/x.git", dest=bad)
        PackageSourceCode().fetchFromGit("https://example.com/x.git", dest="pkg")

    def test_ref_validation(self):
        with self.assertRaises(ValueError):
            PackageSourceCode().fetchFromGit(
                "https://example.com/x.git", dest="pkg", commit="-x"
            )
        with self.assertRaises(ValueError):
            PackageSourceCode().fetchFromGit(
                "https://example.com/x.git", dest="pkg", commit="a b"
            )

    def test_fetch_url_downloads_one_file_without_unpacking(self):
        workspace = os.path.join(self.tmp, "work")
        source = PackageSourceCode().fetchUrl(
            "https://example.com/configs/defconfig?raw=1"
        )
        self.assertEqual(len(source.getActions()), 1)
        self.assertIsNone(source.getDest())

        fake = FakeDownloader(b"CONFIG_TARGET_x86=y\n")
        with mock.patch.object(
            download_module, "find_downloader", return_value=fake
        ):
            result = source.getActions()[0](BuildCtx(workspace))

        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        target = os.path.join(workspace, "src", "defconfig")
        self.assertTrue(os.path.isfile(target))
        with open(target, "rb") as handle:
            self.assertEqual(handle.read(), b"CONFIG_TARGET_x86=y\n")
        self.assertFalse(os.path.isdir(target))

    def test_fetch_url_filename_override_and_sha256(self):
        workspace = os.path.join(self.tmp, "work")
        source = PackageSourceCode().fetchUrl(
            "https://example.com/file.bin",
            dest="cfg",
            filename="defconfig",
            sha256="a" * 64,
        )
        action = source.getActions()[0]
        self.assertIn("-> cfg/defconfig", action.description)

        with mock.patch(
            "lib.package.download_file", return_value=BuildResult.success()
        ) as download:
            result = action(BuildCtx(workspace))

        self.assertEqual(result.result, BUILD_SUCCESS)
        download.assert_called_once_with(
            "https://example.com/file.bin",
            os.path.join(workspace, "src", "cfg", "defconfig"),
            sha256="a" * 64,
        )

    def test_fetch_url_rejects_bad_filenames(self):
        for bad in ("..", ".", "../x", "a/b", "a\\b", "-x", "\0x"):
            with self.subTest(filename=bad):
                with self.assertRaises(ValueError):
                    PackageSourceCode().fetchUrl(
                        "https://example.com/x", filename=bad
                    )

    def test_fetch_url_dest_validation(self):
        for bad in ("/abs", "..", "../x", "-option"):
            with self.subTest(dest=bad):
                with self.assertRaises(ValueError):
                    PackageSourceCode().fetchUrl(
                        "https://example.com/x", dest=bad
                    )

    def test_fetch_url_requires_a_file_name(self):
        with self.assertRaises(ValueError):
            PackageSourceCode().fetchUrl("https://example.com/")
        with self.assertRaises(ValueError):
            PackageSourceCode().fetchUrl("https://example.com/a%2Fb")

    def test_fetch_from_zip_downloads_and_extracts(self):
        workspace = os.path.join(self.tmp, "work")
        source = PackageSourceCode().fetchFromZip(
            "https://example.com/source.zip", dest="pkg"
        )
        self.assertEqual(len(source.getActions()), 1)
        self.assertEqual(source.getDest(), "pkg")
        self.assertIn("-> pkg", source.getActions()[0].description)

        fake = FakeDownloader(
            zip_payload({"hello.txt": "hello", "sub/nested.txt": "nested"})
        )
        with mock.patch.object(
            download_module, "find_downloader", return_value=fake
        ):
            result = source.getActions()[0](BuildCtx(workspace))

        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        package_dir = os.path.join(workspace, "src", "pkg")
        self.assertTrue(os.path.isfile(os.path.join(package_dir, "hello.txt")))
        self.assertTrue(
            os.path.isfile(os.path.join(package_dir, "sub", "nested.txt"))
        )
        self.assertFalse(os.path.exists(os.path.join(package_dir, "source.zip")))

    def test_fetch_from_zip_extracts_tar_gz(self):
        workspace = os.path.join(self.tmp, "work")
        source = PackageSourceCode().fetchFromZip(
            "https://example.com/source.tar.gz"
        )
        fake = FakeDownloader(tar_payload({"README": "hi"}))
        with mock.patch.object(
            download_module, "find_downloader", return_value=fake
        ):
            result = source.getActions()[0](BuildCtx(workspace))

        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        target = os.path.join(workspace, "src", "README")
        self.assertTrue(os.path.isfile(target))
        with open(target, "r", encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "hi")

    def test_fetch_from_zip_rejects_unknown_extension(self):
        with self.assertRaises(ValueError):
            PackageSourceCode().fetchFromZip("https://example.com/source.rar")

    def test_fetch_from_zip_corrupt_archive_is_fatal(self):
        workspace = os.path.join(self.tmp, "work")
        source = PackageSourceCode().fetchFromZip(
            "https://example.com/source.zip"
        )
        fake = FakeDownloader(b"this is not a zip file")
        with mock.patch.object(
            download_module, "find_downloader", return_value=fake
        ):
            result = source.getActions()[0](BuildCtx(workspace))

        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("source.zip", result.fail_msg)

    def test_action_order(self):
        source = (
            PackageSourceCode()
            .fetchFromGit("https://example.com/x.git", dest="pkg", commit="abc")
            .copyFiles(source=self.tmp, dest="pkg")
            .applyPatches(patch=os.path.join(self.tmp, "p.patch"), dest="pkg")
        )
        descriptions = [step.description for step in source.getActions()]
        self.assertEqual(len(descriptions), 3)
        self.assertTrue(descriptions[0].startswith("git fetch"))
        self.assertTrue(descriptions[1].startswith("copy"))
        self.assertTrue(descriptions[2].startswith("apply patches"))

    def test_fetch_without_dest_clones_into_repo_named_dir(self):
        repo = os.path.join(self.tmp, "src", "hello")
        make_repo(repo)
        workspace = os.path.join(self.tmp, "work")
        source = PackageSourceCode().fetchFromGit(repo)
        self.assertEqual(source.getDest(), "hello")

        result = source.getActions()[0](BuildCtx(workspace))
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        checkout = os.path.join(workspace, "src", "hello")
        self.assertTrue(os.path.isfile(os.path.join(checkout, "file.txt")))

    def test_copy_files_runs_in_build_dir(self):
        source_dir = os.path.join(self.tmp, "src")
        os.makedirs(os.path.join(source_dir, "sub"))
        with open(os.path.join(source_dir, "sub", "a.txt"), "w", encoding="utf-8") as handle:
            handle.write("a")

        workspace = os.path.join(self.tmp, "work")
        ctx = BuildCtx(workspace)
        step = (
            PackageSourceCode()
            .copyFiles(source=source_dir, dest="pkg")
            .getActions()[0]
        )
        result = step(ctx)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        target = os.path.join(workspace, "src", "pkg", "sub", "a.txt")
        self.assertTrue(os.path.isfile(target))

    def test_copy_files_missing_source_is_fatal(self):
        ctx = BuildCtx(os.path.join(self.tmp, "work"))
        step = (
            PackageSourceCode()
            .copyFiles(source=os.path.join(self.tmp, "nope"), dest="pkg")
            .getActions()[0]
        )
        self.assertEqual(step(ctx).result, 3)


class TargetPackage(Package):
    def __init__(self, enabled: bool = True, buildtarget=None) -> None:
        super().__init__("demo")
        self.enabled = enabled
        self.condition_calls = 0
        if buildtarget is None:
            buildtarget = [
                BuildTarget(
                    "基础",
                    [
                        "第一步",
                        ConditionalSteps(
                            when=self.condition,
                            steps=["第二步", "第三步"],
                        ),
                    ],
                ),
                BuildTarget("全部", ["基础"]),
            ]
        self.buildtarget = buildtarget

    def condition(self) -> bool:
        self.condition_calls += 1
        return self.enabled

    @build_step("第一步")
    def _first(self):
        return [Step("one", lambda ctx: BuildResult.success())]

    @build_step("第二步")
    def _second(self):
        return [Step("two", lambda ctx: BuildResult.success())]

    @build_step("第三步")
    def _third(self):
        return [Step("three", lambda ctx: BuildResult.success())]


class DuplicateStepPackage(Package):
    def __init__(self) -> None:
        super().__init__("duplicate-steps")

    @build_step("重复")
    def _one(self):
        return []

    @build_step("重复")
    def _two(self):
        return []


class BadFactoryPackage(Package):
    def __init__(self) -> None:
        super().__init__("bad-factory")
        self.buildtarget = [BuildTarget("目标", ["坏"])]

    @build_step("坏")
    def _bad(self):
        return 42


class RaisingFactoryPackage(Package):
    def __init__(self) -> None:
        super().__init__("raising-factory")
        self.buildtarget = [BuildTarget("目标", ["炸"])]

    @build_step("炸")
    def _boom(self):
        raise RuntimeError("boom")


class BuildTargetPackageTests(unittest.TestCase):
    def test_base_package_default_target(self):
        package = Package("hello")
        self.assertEqual(
            [target.target_name for target in package.getBuildTargets()],
            ["准备源码"],
        )
        self.assertEqual(package.default_buildtarget().target_name, "准备源码")
        self.assertEqual(package.getSteps(["准备源码"]), [])
        self.assertIs(
            package.getBuildTarget("准备源码"),
            package.buildtarget[0],
        )

    def test_composition_and_condition_true(self):
        package = TargetPackage()
        self.assertEqual(
            [step.description for step in package.getSteps(["基础"])],
            ["one", "two", "three"],
        )
        self.assertEqual(
            [step.description for step in package.getSteps(["全部"])],
            ["one", "two", "three"],
        )
        self.assertEqual(
            [step.description for step in package.getActions()],
            ["one", "two", "three"],
        )
        self.assertEqual(package.default_buildtarget().target_name, "全部")

    def test_build_plan_preserves_target_hierarchy(self):
        package = TargetPackage()
        plan = package.getBuildPlan(["全部"])
        self.assertEqual(len(plan), 1)
        self.assertIsInstance(plan[0], BuildPlanTarget)
        self.assertEqual(plan[0].target_name, "全部")

        base = plan[0].entries[0]
        self.assertIsInstance(base, BuildPlanTarget)
        self.assertEqual(base.target_name, "基础")
        self.assertEqual(
            [
                entry.step_name
                for entry in base.entries
                if isinstance(entry, BuildPlanStep)
            ],
            ["第一步", "第二步", "第三步"],
        )
        self.assertEqual(
            [step.description for step in plan[0].iter_steps()],
            ["one", "two", "three"],
        )

    def test_condition_false_skips_group(self):
        package = TargetPackage(enabled=False)
        self.assertEqual(
            [step.description for step in package.getSteps(["全部"])],
            ["one"],
        )
        self.assertEqual(package.condition_calls, 1)

    def test_condition_is_evaluated_once_per_group(self):
        package = TargetPackage()
        package.getSteps(["全部"])
        self.assertEqual(package.condition_calls, 1)

    def test_get_steps_requires_a_list(self):
        package = TargetPackage()
        with self.assertRaises(ValueError):
            package.getSteps("基础")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            package.getSteps(("基础",))  # type: ignore[arg-type]

    def test_unknown_target_and_step(self):
        package = TargetPackage()
        with self.assertRaises(ValueError):
            package.getBuildTarget("不存在")
        with self.assertRaises(ValueError):
            package.getSteps(["不存在"])

    def test_invalid_buildtargets_are_rejected(self):
        cases = [
            [BuildTarget("A", ["不存在"])],
            [BuildTarget("A", ["B"]), BuildTarget("B", ["第一步"])],
            [BuildTarget("A", ["A"])],
            [
                BuildTarget("A", ["第一步"]),
                BuildTarget("A", ["第一步"]),
            ],
            [BuildTarget("第一步", ["第一步"])],
        ]
        for buildtarget in cases:
            with self.subTest(buildtarget=buildtarget):
                package = TargetPackage(buildtarget=buildtarget)
                with self.assertRaises(ValueError):
                    package.getSteps([])

    def test_duplicate_step_names_are_rejected(self):
        with self.assertRaises(ValueError):
            DuplicateStepPackage()

    def test_bad_factory_return_is_rejected(self):
        package = BadFactoryPackage()
        with self.assertRaises(TypeError):
            package.getSteps(["目标"])

    def test_factory_exception_is_reported(self):
        package = RaisingFactoryPackage()
        with self.assertRaises(ValueError):
            package.getSteps(["目标"])


class PackageTests(unittest.TestCase):
    def test_name_and_no_description(self):
        package = Package("hello")
        self.assertEqual(package.name, "hello")
        self.assertEqual(package.getActions(), [])
        with self.assertRaises(TypeError):
            Package("hello", description="not supported")  # type: ignore[call-arg]

    def test_actions_come_from_source(self):
        src = PackageSourceCode().fetchFromGithub(
            owner="o", repo="r", dest="p", rev="x"
        )
        package = Package("p", src)
        self.assertEqual(len(package.getActions()), 1)

    def test_invalid_name(self):
        with self.assertRaises(ValueError):
            Package("")


if __name__ == "__main__":
    unittest.main()
