import os
import shutil
import tempfile
import unittest

from lib.build import BuildCtx, BUILD_SUCCESS
from lib.package import Package, PackageSourceCode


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

    def test_empty_dest_means_build_dir(self):
        source = PackageSourceCode().fetchFromGit("https://example.com/x.git")
        self.assertEqual(source.getDest(), ".")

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
