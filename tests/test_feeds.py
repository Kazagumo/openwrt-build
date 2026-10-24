import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from lib.build import BUILD_FATAL, BUILD_SUCCESS, BuildResult
from lib.openwrt import Feed, Feeds, PackageIndex
from lib.openwrt import feeds as feeds_module
from lib.tools import make as make_module
from lib.tools import run as run_module

from tests.helpers import write_packageinfo


class FeedTests(unittest.TestCase):
    def test_conf_line(self):
        self.assertEqual(
            Feed("luci", "https://example.com/luci.git").conf_line(),
            "src-git luci https://example.com/luci.git",
        )
        self.assertEqual(
            Feed("luci", "https://example.com/luci.git", commit="a" * 40).conf_line(),
            "src-git luci https://example.com/luci.git^" + "a" * 40,
        )
        self.assertEqual(
            Feed(
                "luci",
                "https://example.com/luci.git",
                branch="openwrt-24.10",
            ).conf_line(),
            "src-git luci https://example.com/luci.git;openwrt-24.10",
        )

    def test_validation(self):
        with self.assertRaises(ValueError):
            Feed("", "https://example.com/x")
        with self.assertRaises(ValueError):
            Feed("openwrt_local", "https://example.com/x")
        with self.assertRaises(ValueError):
            Feed("luci", "https://example.com/x", commit="xyz")
        with self.assertRaises(ValueError):
            Feed("luci", "https://example.com/x", type="src-svn")
        with self.assertRaises(ValueError):
            Feed(
                "luci",
                "https://example.com/x",
                commit="a" * 40,
                branch="main",
            )
        for branch in (
            "bad branch",
            "bad;branch",
            "bad^branch",
            "bad:branch",
            "bad*branch",
            "-bad",
        ):
            with self.subTest(branch=branch):
                with self.assertRaises(ValueError):
                    Feed("luci", "https://example.com/x", branch=branch)

    def test_local_feed(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "myfeed")
        os.makedirs(path)

        feed = Feed.local("myfeed", path)
        self.assertTrue(feed.is_local)
        self.assertEqual(feed.conf_line(), f"src-link myfeed {os.path.abspath(path)}")
        self.assertEqual(
            Feed("myfeed", path, type="src-link").conf_line(),
            f"src-link myfeed {os.path.abspath(path)}",
        )

    def test_local_feed_validation(self):
        with self.assertRaises(ValueError):
            Feed.local("myfeed", os.path.join(tempfile.mkdtemp(), "missing"))
        with self.assertRaises(ValueError):
            Feed.local("openwrt_local", tempfile.mkdtemp())
        with self.assertRaises(ValueError):
            Feed("myfeed", tempfile.mkdtemp(), type="src-link", commit="a" * 40)
        with self.assertRaises(ValueError):
            Feed("myfeed", tempfile.mkdtemp(), type="src-link", branch="main")


class PackageIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_parse_core_and_feed(self):
        path = os.path.join(self.tmp, ".packageinfo")
        write_packageinfo(
            path,
            [
                ("package/network/services/dropbear/Makefile", ["dropbear"]),
                ("package/feeds/luci/collections/luci/Makefile", ["luci"]),
            ],
        )
        index = PackageIndex.load(path)
        self.assertEqual(index.find("dropbear")[0].feed, None)
        self.assertTrue(index.find("dropbear")[0].is_core)
        self.assertEqual(index.find("luci")[0].feed, "luci")
        self.assertEqual(index.duplicates(), {})

    def test_duplicates(self):
        path = os.path.join(self.tmp, ".packageinfo")
        write_packageinfo(
            path,
            [
                ("package/x/Makefile", ["x"]),
                ("package/feeds/luci/x/Makefile", ["x"]),
            ],
        )
        duplicates = PackageIndex.load(path).duplicates()
        self.assertIn("x", duplicates)
        self.assertEqual(len(duplicates["x"]), 2)


class FeedsConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "openwrt")
        os.makedirs(os.path.join(self.root, "scripts"))
        with open(os.path.join(self.root, "scripts", "feeds"), "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\n")

    def test_write_declared_feeds(self):
        feeds = Feeds(
            self.root,
            self.tmp,
            declared=(Feed("luci", "https://example.com/luci.git"),),
        )
        result = feeds.write_conf()
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        with open(os.path.join(self.root, "feeds.conf"), encoding="utf-8") as handle:
            content = handle.read()
        self.assertIn("src-git luci https://example.com/luci.git", content)
        self.assertIn("# generated by openwrt-build", content)

    def test_append_local_src_link(self):
        feeds = Feeds(self.root, self.tmp)
        local = os.path.join(self.tmp, "local-feeds")
        result = feeds.write_conf(local_feed_dir=local)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        with open(os.path.join(self.root, "feeds.conf"), encoding="utf-8") as handle:
            content = handle.read()
        self.assertIn(f"src-link openwrt_local {local}", content)
        self.assertEqual(feeds.configured_feeds()["openwrt_local"], local)

    def test_declared_feeds_plus_local(self):
        feeds = Feeds(
            self.root,
            self.tmp,
            declared=(Feed("luci", "https://example.com/luci.git"),),
        )
        local = os.path.join(self.tmp, "local-feeds")
        self.assertEqual(
            feeds.write_conf(local_feed_dir=local).result, BUILD_SUCCESS
        )
        with open(os.path.join(self.root, "feeds.conf"), encoding="utf-8") as handle:
            content = handle.read()
        self.assertIn("src-git luci https://example.com/luci.git", content)
        self.assertIn(f"src-link openwrt_local {local}", content)

    def test_import_local_feed(self):
        local_feed = os.path.join(self.tmp, "myfeed")
        os.makedirs(local_feed)
        feeds = Feeds(
            self.root,
            self.tmp,
            declared=(Feed.local("myfeed", local_feed),),
        )
        self.assertEqual(feeds.write_conf().result, BUILD_SUCCESS)
        with open(os.path.join(self.root, "feeds.conf"), encoding="utf-8") as handle:
            content = handle.read()
        self.assertIn(f"src-link myfeed {local_feed}", content)
        self.assertEqual(feeds.configured_feeds()["myfeed"], local_feed)

    def test_existing_default_is_preserved(self):
        with open(
            os.path.join(self.root, "feeds.conf.default"), "w", encoding="utf-8"
        ) as handle:
            handle.write("src-git packages https://example.com/packages.git\n")
            handle.write("src-git openwrt_local /stale\n")
        feeds = Feeds(self.root, self.tmp)
        feeds.write_conf(local_feed_dir=os.path.join(self.tmp, "local-feeds"))
        with open(os.path.join(self.root, "feeds.conf"), encoding="utf-8") as handle:
            content = handle.read()
        self.assertIn("packages", content)
        self.assertNotIn("/stale", content)
        self.assertEqual(content.count("openwrt_local"), 1)

    def test_noop_when_nothing_to_write(self):
        feeds = Feeds(self.root, self.tmp)
        self.assertEqual(feeds.write_conf().result, BUILD_SUCCESS)
        self.assertFalse(os.path.exists(os.path.join(self.root, "feeds.conf")))

    def test_configured_feeds(self):
        feeds = Feeds(
            self.root,
            self.tmp,
            declared=(
                Feed("luci", "https://example.com/luci.git", commit="a" * 40),
                Feed("packages", "https://example.com/packages.git"),
                Feed(
                    "routing",
                    "https://example.com/routing.git",
                    branch="openwrt-24.10",
                ),
            ),
        )
        feeds.write_conf()
        configured = feeds.configured_feeds()
        self.assertEqual(configured["luci"], "https://example.com/luci.git^" + "a" * 40)
        self.assertEqual(configured["packages"], "https://example.com/packages.git")
        self.assertEqual(
            configured["routing"],
            "https://example.com/routing.git;openwrt-24.10",
        )


class FeedsCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "openwrt")
        os.makedirs(os.path.join(self.root, "scripts"))
        self.script = os.path.join(self.root, "scripts", "feeds")
        with open(self.script, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\n")
        self.feeds = Feeds(self.root, self.tmp)

    def _ok(self, args):
        return subprocess.CompletedProcess(args, 0, "", "")

    def test_update_uses_all_feeds(self):
        captured = {}

        def fake_run(args, **kwargs):
            captured["args"] = args
            captured["cwd"] = kwargs.get("cwd")
            return self._ok(args)

        with mock.patch.object(run_module.subprocess, "run", fake_run):
            result = self.feeds.update()
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertEqual(captured["args"], [self.script, "update", "-a"])
        self.assertEqual(captured["cwd"], self.root)

    def test_update_switches_branch_before_update(self):
        feeds = Feeds(
            self.root,
            self.tmp,
            declared=(
                Feed(
                    "luci",
                    "https://example.com/luci.git",
                    branch="openwrt-24.10",
                ),
            ),
        )
        repo = os.path.join(self.root, "feeds", "luci")
        os.makedirs(repo)
        events = []

        def fake_switch(path, branch):
            events.append(("switch", path, branch))
            return BuildResult.success()

        def fake_run(args, **kwargs):
            events.append(("update", args))
            return self._ok(args)

        with mock.patch.object(
            feeds_module, "switch_branch", fake_switch
        ), mock.patch.object(run_module, "run", fake_run):
            result = feeds.update()
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertEqual(
            events,
            [
                ("switch", repo, "openwrt-24.10"),
                ("update", [self.script, "update", "-a"]),
            ],
        )

    def test_update_stops_when_branch_switch_fails(self):
        feeds = Feeds(
            self.root,
            self.tmp,
            declared=(
                Feed(
                    "luci",
                    "https://example.com/luci.git",
                    branch="openwrt-24.10",
                ),
            ),
        )
        os.makedirs(os.path.join(self.root, "feeds", "luci"))
        with mock.patch.object(
            feeds_module,
            "switch_branch",
            return_value=BuildResult.fatal("branch failed"),
        ), mock.patch.object(run_module, "run") as run:
            result = feeds.update()
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("branch failed", result.fail_msg)
        run.assert_not_called()

    def test_switch_branches_skips_missing_repo(self):
        feeds = Feeds(
            self.root,
            self.tmp,
            declared=(
                Feed(
                    "luci",
                    "https://example.com/luci.git",
                    branch="openwrt-24.10",
                ),
            ),
        )
        with mock.patch.object(feeds_module, "switch_branch") as switch:
            result = feeds.switch_branches()
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        switch.assert_not_called()

    def test_switch_branches_reports_switch_failure(self):
        feeds = Feeds(
            self.root,
            self.tmp,
            declared=(
                Feed(
                    "luci",
                    "https://example.com/luci.git",
                    branch="openwrt-24.10",
                ),
            ),
        )
        os.makedirs(os.path.join(self.root, "feeds", "luci"))
        with mock.patch.object(
            feeds_module,
            "switch_branch",
            return_value=BuildResult.fatal("boom"),
        ):
            result = feeds.switch_branches()
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("boom", result.fail_msg)

    def test_install_batches_one_feed(self):
        write_packageinfo(
            os.path.join(self.root, "feeds", "luci.index"),
            [("feeds/luci/collections/luci/Makefile", ["luci", "luci-ssl"])],
        )
        captured = {}

        def fake_run(args, **kwargs):
            captured["args"] = args
            return self._ok(args)

        with mock.patch.object(run_module.subprocess, "run", fake_run):
            result = self.feeds.install("luci", ["luci", "luci-ssl"])
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertEqual(
            captured["args"],
            [self.script, "install", "-p", "luci", "luci", "luci-ssl"],
        )

    def test_install_override_adds_f(self):
        write_packageinfo(
            os.path.join(self.root, "feeds", "luci.index"),
            [("feeds/luci/collections/luci/Makefile", ["luci"])],
        )
        captured = {}

        def fake_run(args, **kwargs):
            captured["args"] = args
            return self._ok(args)

        with mock.patch.object(run_module.subprocess, "run", fake_run):
            result = self.feeds.install("luci", ["luci"], override=True)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertEqual(
            captured["args"], [self.script, "install", "-f", "-p", "luci", "luci"]
        )

    def test_install_unknown_package_is_fatal(self):
        write_packageinfo(
            os.path.join(self.root, "feeds", "luci.index"),
            [("feeds/luci/collections/luci/Makefile", ["luci"])],
        )
        result = self.feeds.install("luci", ["nope"])
        self.assertEqual(result.result, BUILD_FATAL)

    def test_install_duplicate_index_is_fatal(self):
        write_packageinfo(
            os.path.join(self.root, "feeds", "luci.index"),
            [
                ("feeds/luci/a/luci/Makefile", ["luci"]),
                ("feeds/luci/b/luci/Makefile", ["luci"]),
            ],
        )
        result = self.feeds.install("luci", ["luci"])
        self.assertEqual(result.result, BUILD_FATAL)

    def test_verify_commits(self):
        feeds = Feeds(
            self.root,
            self.tmp,
            declared=(Feed("luci", "https://example.com/luci.git", commit="abcdef0"),),
        )
        feeds.write_conf()
        os.makedirs(os.path.join(self.root, "feeds", "luci"))
        with mock.patch.object(
            feeds_module, "head_commit", return_value="abcdef0" + "0" * 33
        ):
            self.assertEqual(feeds.verify_commits().result, BUILD_SUCCESS)
        with mock.patch.object(
            feeds_module, "head_commit", return_value="1" * 40
        ):
            self.assertEqual(feeds.verify_commits().result, BUILD_FATAL)

    def test_verify_branch(self):
        feeds = Feeds(
            self.root,
            self.tmp,
            declared=(
                Feed(
                    "luci",
                    "https://example.com/luci.git",
                    branch="openwrt-24.10",
                ),
            ),
        )
        os.makedirs(os.path.join(self.root, "feeds", "luci"))
        with mock.patch.object(
            feeds_module,
            "current_branch",
            return_value="openwrt-24.10",
        ):
            self.assertEqual(feeds.verify_commits().result, BUILD_SUCCESS)
        with mock.patch.object(
            feeds_module, "current_branch", return_value="master"
        ):
            result = feeds.verify_commits()
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("expected 'openwrt-24.10'", result.fail_msg)

    def test_prepare_tmpinfo(self):
        captured = {}

        def fake_run(args, **kwargs):
            captured["args"] = args
            return self._ok(args)

        with mock.patch.object(
            make_module, "find_make", return_value="/usr/bin/make"
        ), mock.patch.object(run_module.subprocess, "run", fake_run):
            result = self.feeds.prepare_tmpinfo()
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertEqual(
            captured["args"], ["/usr/bin/make", "-s", "prepare-tmpinfo"]
        )

    def test_prepare_tmpinfo_without_make(self):
        with mock.patch.object(make_module, "find_make", return_value=None):
            result = self.feeds.prepare_tmpinfo()
        self.assertEqual(result.result, BUILD_FATAL)

    def test_available_missing(self):
        with self.assertRaises(FileNotFoundError):
            self.feeds.available("luci")

    def test_packageinfo_missing(self):
        with self.assertRaises(FileNotFoundError):
            self.feeds.packageinfo()


if __name__ == "__main__":
    unittest.main()
