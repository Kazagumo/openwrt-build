import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from lib.build import BUILD_FATAL, BUILD_SUCCESS, BuildCtx, BuildResult
from lib.executor import execute_steps
from lib.openwrt import Feed, Feeds, PackageIndex
from lib.package import PackageSourceCode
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
        missing = os.path.join(tempfile.mkdtemp(), "missing")
        feed = Feed.local("myfeed", missing)
        self.assertEqual(feed.url, os.path.abspath(missing))
        with self.assertRaises(ValueError):
            Feed.local("openwrt_local", tempfile.mkdtemp())
        with self.assertRaises(ValueError):
            Feed("myfeed", tempfile.mkdtemp(), type="src-link", commit="a" * 40)
        with self.assertRaises(ValueError):
            Feed("myfeed", tempfile.mkdtemp(), type="src-link", branch="main")


class FeedSourceTests(unittest.TestCase):
    """``Feed(src=...)`` applies package-style actions to a feed checkout."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "openwrt")
        self.checkout = os.path.join(self.root, "feeds", "luci")
        os.makedirs(self.checkout)
        self.mods = os.path.join(self.tmp, "mods")
        os.makedirs(self.mods)
        with open(
            os.path.join(self.mods, "override.conf"), "w", encoding="utf-8"
        ) as handle:
            handle.write("enabled\n")

    def _source(self):
        return PackageSourceCode().copyFiles(self.mods, dest="")

    def test_feed_accepts_source(self):
        src = self._source()
        feed = Feed("luci", "https://example.com/luci.git", src=src)
        self.assertIs(feed.src, src)
        self.assertTrue(feed.has_source)
        self.assertFalse(
            Feed("luci", "https://example.com/luci.git").has_source
        )

    def test_feed_rejects_bad_source(self):
        with self.assertRaises(TypeError):
            Feed("luci", "https://example.com/luci.git", src="patch")

    def test_feed_dir(self):
        feeds = Feeds(
            self.root,
            self.tmp,
            declared=(Feed("luci", "https://example.com/luci.git"),),
        )
        self.assertEqual(feeds.feed_dir("luci"), self.checkout)

    def test_local_feed_dir_is_its_path(self):
        local = os.path.join(self.tmp, "myfeed")
        os.makedirs(local)
        feeds = Feeds(
            self.root, self.tmp, declared=(Feed.local("myfeed", local),)
        )
        self.assertEqual(feeds.feed_dir("myfeed"), local)

    def test_source_steps_are_scoped_to_the_checkout(self):
        feed = Feed("luci", "https://example.com/luci.git", src=self._source())
        feeds = Feeds(self.root, self.tmp, declared=(feed,))
        steps = feeds.source_steps()
        self.assertEqual(
            [step.description.split(":")[0] for step in steps],
            ["verify feed luci checkout", "feed luci"],
        )
        check, action = steps
        self.assertIsNone(check.scope)
        ctx = BuildCtx(self.tmp)
        self.assertEqual(action.scope(ctx), self.checkout)

    def test_executor_applies_source_and_skips_missing_checkout(self):
        feed = Feed("luci", "https://example.com/luci.git", src=self._source())
        feeds = Feeds(self.root, self.tmp, declared=(feed,))
        steps = feeds.source_steps()
        workspace = tempfile.mkdtemp(dir=self.tmp)
        ctx = BuildCtx(workspace)

        self.assertEqual(execute_steps(steps, ctx).result, BUILD_SUCCESS)
        self.assertTrue(
            os.path.isfile(os.path.join(self.checkout, "override.conf"))
        )

        shutil.rmtree(self.checkout)
        failed = execute_steps(steps, ctx)
        self.assertEqual(failed.result, BUILD_FATAL)
        self.assertIn("not checked out", failed.fail_msg)
        # The executor must not create an empty checkout for the action.
        self.assertFalse(os.path.exists(self.checkout))

    def test_reset_discards_edits_only_for_feeds_with_source(self):
        repo = os.path.join(self.root, "feeds", "luci")
        shutil.rmtree(repo)
        os.makedirs(repo)
        subprocess.run(
            ["git", "init", "-q", repo],
            check=True, capture_output=True,
        )
        for key, value in (
            ("user.email", "test@example.com"),
            ("user.name", "test"),
        ):
            subprocess.run(
                ["git", "-C", repo, "config", key, value],
                check=True, capture_output=True,
            )
        tracked = os.path.join(repo, "Makefile")
        with open(tracked, "w", encoding="utf-8") as handle:
            handle.write("original\n")
        subprocess.run(
            ["git", "-C", repo, "add", "Makefile"],
            check=True, capture_output=True,
        )
        subprocess.run(
            ["git", "-C", repo, "commit", "-qm", "init"],
            check=True, capture_output=True,
        )

        with open(tracked, "w", encoding="utf-8") as handle:
            handle.write("patched\n")
        with open(os.path.join(repo, "added.txt"), "w", encoding="utf-8") as handle:
            handle.write("copied\n")

        feeds = Feeds(
            self.root,
            self.tmp,
            declared=(
                Feed(
                    "luci",
                    "https://example.com/luci.git",
                    src=self._source(),
                ),
                Feed.local("myfeed", self.mods),
            ),
        )
        result = feeds.reset_modified_feeds()
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        with open(tracked, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "original\n")
        self.assertFalse(os.path.exists(os.path.join(repo, "added.txt")))
        # The src-link feed is user-owned and keeps its files.
        self.assertTrue(os.path.isfile(os.path.join(self.mods, "override.conf")))

    def test_reset_leaves_clean_feed_alone(self):
        repo = os.path.join(self.root, "feeds", "luci")
        shutil.rmtree(repo)
        os.makedirs(repo)
        subprocess.run(
            ["git", "init", "-q", repo], check=True, capture_output=True
        )
        feeds = Feeds(
            self.root,
            self.tmp,
            declared=(
                Feed(
                    "luci",
                    "https://example.com/luci.git",
                    src=self._source(),
                ),
            ),
        )
        self.assertEqual(feeds.reset_modified_feeds().result, BUILD_SUCCESS)
        self.assertTrue(os.path.isdir(os.path.join(repo, ".git")))

    def test_verify_step_reports_missing_checkout(self):
        shutil.rmtree(self.checkout)
        feed = Feed("luci", "https://example.com/luci.git", src=self._source())
        feeds = Feeds(self.root, self.tmp, declared=(feed,))
        check = feeds.source_steps()[0]
        result = check(BuildCtx(self.tmp))
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("run feeds update first", result.fail_msg)

    def test_apply_sources_writes_into_the_checkout(self):
        feed = Feed("luci", "https://example.com/luci.git", src=self._source())
        feeds = Feeds(self.root, self.tmp, declared=(feed,))
        result = feeds.apply_sources(BuildCtx(self.tmp))
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertTrue(
            os.path.isfile(os.path.join(self.checkout, "override.conf"))
        )

    def test_feeds_without_source_produce_no_steps(self):
        feeds = Feeds(
            self.root,
            self.tmp,
            declared=(Feed("luci", "https://example.com/luci.git"),),
        )
        self.assertEqual(feeds.source_steps(), [])

    def test_missing_checkout_fails(self):
        shutil.rmtree(self.checkout)
        feed = Feed("luci", "https://example.com/luci.git", src=self._source())
        feeds = Feeds(self.root, self.tmp, declared=(feed,))
        result = feeds.apply_sources(BuildCtx(self.tmp))
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("not checked out", result.fail_msg)
        self.assertFalse(
            os.path.exists(os.path.join(self.checkout, "override.conf"))
        )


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

    def _write_raw(self, content: str) -> str:
        path = os.path.join(self.tmp, ".packageinfo")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        return path

    def test_parse_provides_and_variants(self):
        path = self._write_raw(
            "Source-Makefile: feeds/packages/net/wget/Makefile\n"
            "\n"
            "Package: wget-ssl\n"
            "Provides: @wget-ssl-any wget @wget-any\n"
            "Build-Variant: ssl\n"
            "\n"
            "Package: wget-nossl\n"
            "Provides: @wget-nossl-any wget @wget-any\n"
            "Build-Variant: nossl\n"
            "\n"
            "@@\n"
        )
        index = PackageIndex.load(path)
        self.assertEqual(index.find("wget"), ())
        providers = index.providers("wget")
        self.assertEqual([entry.name for entry in providers], ["wget-ssl", "wget-nossl"])
        self.assertEqual(providers[0].provides, ("wget",))
        self.assertEqual(providers[0].build_variant, "ssl")

    def test_select_virtual_same_source_prefers_first_provider(self):
        path = self._write_raw(
            "Source-Makefile: feeds/packages/net/wget/Makefile\n"
            "\n"
            "Package: wget-ssl\n"
            "Provides: @wget-ssl-any wget @wget-any\n"
            "Build-Variant: ssl\n"
            "\n"
            "Package: wget-nossl\n"
            "Provides: @wget-nossl-any wget @wget-any\n"
            "Build-Variant: nossl\n"
            "\n"
            "@@\n"
        )
        index = PackageIndex.load(path)
        selected = index.select("wget", feed="packages")
        self.assertEqual(selected.name, "wget-ssl")
        self.assertEqual(selected.feed, "packages")

    def test_select_virtual_prefers_default_variant(self):
        path = self._write_raw(
            "Source-Makefile: feeds/packages/mail/msmtp/Makefile\n"
            "\n"
            "Package: msmtp\n"
            "Provides: @msmtp-any msmtp-virtual\n"
            "Build-Variant: ssl\n"
            "Default-Variant: ssl\n"
            "\n"
            "Package: msmtp-nossl\n"
            "Provides: @msmtp-nossl-any msmtp-virtual\n"
            "Build-Variant: nossl\n"
            "\n"
            "@@\n"
        )
        index = PackageIndex.load(path)
        self.assertEqual(
            index.select("msmtp-virtual", feed="packages").name, "msmtp"
        )

    def test_select_virtual_across_sources_is_ambiguous(self):
        path = self._write_raw(
            "Source-Makefile: feeds/packages/a/a/Makefile\n"
            "\n"
            "Package: a\n"
            "Provides: virtual\n"
            "\n"
            "@@\n"
            "\n"
            "Source-Makefile: feeds/packages/b/b/Makefile\n"
            "\n"
            "Package: b\n"
            "Provides: virtual\n"
            "\n"
            "@@\n"
        )
        index = PackageIndex.load(path)
        with self.assertRaises(ValueError):
            index.select("virtual", feed="packages")

    def test_select_wrong_feed_reports_location(self):
        path = self._write_raw(
            "Source-Makefile: feeds/luci/applications/luci-app-x/Makefile\n"
            "\n"
            "Package: luci-app-x\n"
            "\n"
            "@@\n"
        )
        index = PackageIndex.load(path)
        with self.assertRaises(ValueError) as raised:
            index.select("luci-app-x", feed="packages")
        self.assertIn("luci", str(raised.exception))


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

    def test_missing_local_feed_fails_when_writing_conf(self):
        missing = os.path.join(self.tmp, "missing-feed")
        feeds = Feeds(
            self.root,
            self.tmp,
            declared=(Feed.local("myfeed", missing),),
        )
        result = feeds.write_conf()
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("path does not exist", result.fail_msg)
        self.assertFalse(
            os.path.exists(os.path.join(self.root, "feeds.conf"))
        )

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

    def _write_packages_index(self) -> None:
        path = os.path.join(self.root, "feeds", "packages.index")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(
                "Source-Makefile: feeds/packages/net/wget/Makefile\n"
                "\n"
                "Package: wget-ssl\n"
                "Provides: @wget-ssl-any wget @wget-any\n"
                "Build-Variant: ssl\n"
                "\n"
                "Package: wget-nossl\n"
                "Provides: @wget-nossl-any wget @wget-any\n"
                "Build-Variant: nossl\n"
                "\n"
                "@@\n"
                "\n"
                "Source-Makefile: feeds/packages/admin/btop/Makefile\n"
                "\n"
                "Package: btop\n"
                "\n"
                "@@\n"
            )

    def test_install_virtual_package_batches_with_regular_packages(self):
        self._write_packages_index()
        captured = {}

        def fake_run(args, **kwargs):
            captured["args"] = args
            return self._ok(args)

        with mock.patch.object(run_module.subprocess, "run", fake_run):
            result = self.feeds.install("packages", ["wget", "btop"])
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertEqual(
            captured["args"],
            [self.script, "install", "-p", "packages", "wget", "btop"],
        )

    def test_install_reports_every_missing_package_without_running(self):
        self._write_packages_index()
        with mock.patch.object(run_module.subprocess, "run") as run:
            result = self.feeds.install("packages", ["wget", "missing", "btop"])
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertIn("missing", result.fail_msg)
        self.assertNotIn("wget", result.fail_msg)
        run.assert_not_called()

    def test_check_install_collects_all_problems(self):
        self._write_packages_index()
        problems = self.feeds.check_install(
            "packages", ["wget", "missing", "also-missing"]
        )
        self.assertEqual(len(problems), 2)
        self.assertIn("missing", problems[0])
        self.assertIn("also-missing", problems[1])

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
