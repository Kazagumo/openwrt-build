import os
import shutil
import tempfile
import unittest
from unittest import mock

from lib.build import BUILD_FATAL, BUILD_SUCCESS, BUILD_FAIL_UNRECOVERABLE
from lib.tools import run as run_module
from lib.tools.git import fetch_repo, head_commit, is_tracked

from tests.helpers import make_repo


class GitFetchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "source")
        self.revs = make_repo(self.repo)

    def _dest(self, name="checkout"):
        return os.path.join(self.tmp, name)

    def test_clone_default_branch(self):
        dest = self._dest()
        result = fetch_repo(self.repo, dest)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertEqual(head_commit(dest), self.revs["second"])

    def test_clone_tag(self):
        dest = self._dest()
        result = fetch_repo(self.repo, dest, "v1")
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertEqual(head_commit(dest), self.revs["first"])

    def test_clone_full_sha(self):
        dest = self._dest()
        result = fetch_repo(self.repo, dest, self.revs["first"])
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertEqual(head_commit(dest), self.revs["first"])

    def test_reuse_and_fast_path(self):
        dest = self._dest()
        self.assertEqual(fetch_repo(self.repo, dest).result, BUILD_SUCCESS)
        self.assertEqual(
            fetch_repo(self.repo, dest, self.revs["first"]).result, BUILD_SUCCESS
        )
        self.assertEqual(head_commit(dest), self.revs["first"])
        # Already at the requested commit: the fast path must succeed too.
        self.assertEqual(
            fetch_repo(self.repo, dest, self.revs["first"]).result, BUILD_SUCCESS
        )

    def test_empty_destination_is_replaced(self):
        dest = self._dest()
        os.makedirs(dest)
        result = fetch_repo(self.repo, dest)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertEqual(head_commit(dest), self.revs["second"])

    def test_non_repo_destination_is_fatal(self):
        dest = self._dest()
        os.makedirs(dest)
        with open(os.path.join(dest, "keep.txt"), "w", encoding="utf-8") as handle:
            handle.write("x")
        result = fetch_repo(self.repo, dest)
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("not a git repository", result.fail_msg)

    def test_origin_mismatch_is_fatal(self):
        other = os.path.join(self.tmp, "other")
        make_repo(other)
        dest = self._dest()
        self.assertEqual(fetch_repo(self.repo, dest).result, BUILD_SUCCESS)
        result = fetch_repo(other, dest)
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("tracks", result.fail_msg)

    def test_missing_git_is_fatal(self):
        dest = self._dest("fresh")
        with mock.patch.object(
            run_module.subprocess, "run", side_effect=OSError("no git")
        ):
            result = fetch_repo(self.repo, dest)
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("git is not available", result.fail_msg)

    def test_unknown_ref_is_unrecoverable(self):
        dest = self._dest()
        result = fetch_repo(self.repo, dest, "does-not-exist")
        self.assertEqual(result.result, BUILD_FAIL_UNRECOVERABLE)
        self.assertNotEqual(result.fail_msg, "")


class GitQueryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "repo")
        make_repo(self.repo)

    def test_is_tracked(self):
        self.assertTrue(is_tracked(self.repo, "file.txt"))
        self.assertFalse(is_tracked(self.repo, "missing.txt"))

    def test_head_commit(self):
        self.assertEqual(len(head_commit(self.repo) or ""), 40)
        self.assertIsNone(head_commit(os.path.join(self.tmp, "nope")))


if __name__ == "__main__":
    unittest.main()
