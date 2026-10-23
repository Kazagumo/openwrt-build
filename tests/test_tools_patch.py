import os
import shutil
import tempfile
import unittest

from lib.tools.patch import apply_patch_file, is_applied, list_patch_files

from tests.helpers import git, make_repo


class PatchListTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _touch(self, path: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("x")

    def test_directory_order_and_filtering(self):
        root = os.path.join(self.tmp, "patches")
        self._touch(os.path.join(root, "B.patch"))
        self._touch(os.path.join(root, "a.patch"))
        self._touch(os.path.join(root, ".hidden"))
        self._touch(os.path.join(root, "old.orig"))
        self._touch(os.path.join(root, "bad.rej"))
        os.makedirs(os.path.join(root, "sub"))
        self._touch(os.path.join(root, "sub", "nested.patch"))

        names = [os.path.basename(p) for p in list_patch_files(root)]
        self.assertEqual(names, ["a.patch", "B.patch"])

    def test_single_file(self):
        path = os.path.join(self.tmp, "one.patch")
        self._touch(path)
        self.assertEqual(list_patch_files(path), [path])


class PatchApplyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "repo")
        make_repo(self.repo)
        self.patch = os.path.join(self.tmp, "change.patch")
        with open(self.patch, "w", encoding="utf-8") as handle:
            handle.write(
                "--- a/file.txt\n"
                "+++ b/file.txt\n"
                "@@ -1 +1 @@\n"
                "-two\n"
                "+three\n"
            )

    def test_apply_is_idempotent(self):
        self.assertFalse(is_applied(self.patch, self.repo))
        self.assertIsNone(apply_patch_file(self.patch, self.repo))
        self.assertTrue(is_applied(self.patch, self.repo))
        self.assertEqual(
            git(self.repo, "diff", "--", "file.txt").returncode, 0
        )
        with open(os.path.join(self.repo, "file.txt"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "three\n")

    def test_conflict_reports_error(self):
        with open(os.path.join(self.repo, "file.txt"), "w", encoding="utf-8") as handle:
            handle.write("unrelated\n")
        self.assertFalse(is_applied(self.patch, self.repo))
        self.assertIsNotNone(apply_patch_file(self.patch, self.repo))


if __name__ == "__main__":
    unittest.main()
