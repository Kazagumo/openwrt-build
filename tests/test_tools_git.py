import os
import shutil
import tempfile
import unittest
from unittest import mock

from lib.build import BUILD_FATAL, BUILD_SUCCESS, BUILD_FAIL_UNRECOVERABLE
from lib.tools import run as run_module
from lib.tools.git import (
    current_branch,
    fetch_repo,
    head_commit,
    is_tracked,
    switch_branch,
)

from tests.helpers import git, git_ok, make_repo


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

    def test_non_repo_destination_is_replaced(self):
        dest = self._dest()
        os.makedirs(dest)
        with open(os.path.join(dest, "keep.txt"), "w", encoding="utf-8") as handle:
            handle.write("x")
        with self.assertLogs("openwrt-build", level="WARNING") as logs:
            result = fetch_repo(self.repo, dest)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertIn("not a git repository", "\n".join(logs.output))
        self.assertFalse(os.path.exists(os.path.join(dest, "keep.txt")))
        self.assertEqual(head_commit(dest), self.revs["second"])

    def test_file_destination_is_replaced(self):
        dest = self._dest()
        with open(dest, "w", encoding="utf-8") as handle:
            handle.write("x")
        with self.assertLogs("openwrt-build", level="WARNING"):
            result = fetch_repo(self.repo, dest)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertEqual(head_commit(dest), self.revs["second"])

    def test_removal_failure_is_fatal(self):
        dest = self._dest()
        os.makedirs(dest)
        with open(os.path.join(dest, "keep.txt"), "w", encoding="utf-8"):
            pass
        with mock.patch(
            "lib.tools.git.shutil.rmtree", side_effect=OSError("denied")
        ):
            with self.assertLogs("openwrt-build", level="WARNING"):
                result = fetch_repo(self.repo, dest)
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("cannot remove", result.fail_msg)

    def test_origin_mismatch_is_replaced(self):
        other = os.path.join(self.tmp, "other")
        make_repo(other)
        dest = self._dest()
        self.assertEqual(fetch_repo(self.repo, dest).result, BUILD_SUCCESS)
        with self.assertLogs("openwrt-build", level="WARNING") as logs:
            result = fetch_repo(other, dest)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertIn("tracks", "\n".join(logs.output))
        self.assertEqual(head_commit(dest), head_commit(other))
        self.assertEqual(
            git(dest, "remote", "get-url", "origin").stdout.strip(), other
        )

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


class GitBranchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.source = os.path.join(self.tmp, "source")
        make_repo(self.source)
        git_ok(self.source, "checkout", "-q", "-b", "feature")
        with open(
            os.path.join(self.source, "file.txt"), "w", encoding="utf-8"
        ) as handle:
            handle.write("feature\n")
        git_ok(self.source, "commit", "-qam", "feature")
        self.feature_rev = git_ok(self.source, "rev-parse", "HEAD")
        git_ok(self.source, "checkout", "-q", "master")

        self.dest = os.path.join(self.tmp, "checkout")
        result = fetch_repo(self.source, self.dest)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)

    def test_switch_branch_tracks_remote(self):
        result = switch_branch(self.dest, "feature")
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertEqual(current_branch(self.dest), "feature")
        self.assertEqual(head_commit(self.dest), self.feature_rev)
        with open(
            os.path.join(self.dest, "file.txt"), encoding="utf-8"
        ) as handle:
            self.assertEqual(handle.read(), "feature\n")
        self.assertEqual(git(self.dest, "pull", "--ff-only").returncode, 0)

    def test_switch_missing_branch_is_unrecoverable(self):
        result = switch_branch(self.dest, "does-not-exist")
        self.assertEqual(result.result, BUILD_FAIL_UNRECOVERABLE)

    def test_switch_non_repo_is_fatal(self):
        result = switch_branch(os.path.join(self.tmp, "missing"), "master")
        self.assertEqual(result.result, BUILD_FATAL)

    def test_current_branch_detached_or_missing(self):
        git_ok(self.dest, "checkout", "-q", "--detach")
        self.assertIsNone(current_branch(self.dest))
        self.assertIsNone(current_branch(os.path.join(self.tmp, "missing")))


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
