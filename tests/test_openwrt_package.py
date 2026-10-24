import os
import shutil
import tempfile
import unittest

from lib.openwrt import (
    FeedPackages,
    OpenWrtPackage,
    PackageEntry,
    PackageIndex,
)
from lib.package import PackageSourceCode


def make_index(entries: list[tuple[str, str, str | None]]) -> PackageIndex:
    index = PackageIndex()
    for name, source, feed in entries:
        index._append(PackageEntry(name=name, source_makefile=source, feed=feed))
    return index


def make_virtual_index() -> PackageIndex:
    index = PackageIndex()
    index._append(
        PackageEntry(
            name="wget-ssl",
            source_makefile="feeds/packages/net/wget/Makefile",
            feed="packages",
            provides=("wget",),
            build_variant="ssl",
        )
    )
    index._append(
        PackageEntry(
            name="wget-nossl",
            source_makefile="feeds/packages/net/wget/Makefile",
            feed="packages",
            provides=("wget",),
            build_variant="nossl",
        )
    )
    index._append(
        PackageEntry(
            name="btop",
            source_makefile="feeds/packages/admin/btop/Makefile",
            feed="packages",
        )
    )
    return index


class OpenWrtPackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.local = os.path.join(self.tmp, "hello")
        os.makedirs(self.local)
        with open(os.path.join(self.local, "Makefile"), "w", encoding="utf-8") as handle:
            handle.write("include $(TOPDIR)/rules.mk\n")

    def test_core_resolution(self):
        package = OpenWrtPackage("dropbear")
        self.assertEqual(package.kind, "auto")
        result = package.resolve(
            make_index([("dropbear", "package/network/services/dropbear/Makefile", None)])
        )
        self.assertEqual(result.status, "core")

    def test_feed_resolution(self):
        package = OpenWrtPackage("luci", feed="luci")
        self.assertEqual(package.kind, "feed")
        result = package.resolve(
            make_index(
                [("luci", "package/feeds/luci/collections/luci/Makefile", "luci")]
            )
        )
        self.assertEqual(result.status, "feed")

    def test_virtual_feed_resolution_and_config_name(self):
        package = OpenWrtPackage("wget", feed="packages")
        index = make_virtual_index()
        result = package.resolve(index)
        self.assertEqual(result.status, "feed")
        self.assertEqual(package.config_name(index), "wget-ssl")

    def test_virtual_ambiguous_config_name_is_rejected(self):
        index = PackageIndex()
        index._append(
            PackageEntry(
                name="a",
                source_makefile="feeds/packages/a/Makefile",
                feed="packages",
                provides=("virtual",),
            )
        )
        index._append(
            PackageEntry(
                name="b",
                source_makefile="feeds/packages/b/Makefile",
                feed="packages",
                provides=("virtual",),
            )
        )
        with self.assertRaises(ValueError):
            OpenWrtPackage("virtual", feed="packages").config_name(index)

    def test_feed_mismatch_is_collision(self):
        package = OpenWrtPackage("luci", feed="luci")
        result = package.resolve(
            make_index([("luci", "package/network/services/luci/Makefile", None)])
        )
        self.assertEqual(result.status, "collision")

        result = package.resolve(
            make_index(
                [("luci", "package/feeds/packages/utils/luci/Makefile", "packages")]
            )
        )
        self.assertEqual(result.status, "collision")

    def test_missing_and_collision(self):
        package = OpenWrtPackage("x")
        self.assertEqual(package.resolve(make_index([])).status, "missing")
        result = package.resolve(
            make_index(
                [
                    ("x", "package/x/Makefile", None),
                    ("x", "package/feeds/f/x/Makefile", "f"),
                ]
            )
        )
        self.assertEqual(result.status, "collision")

    def test_local_path(self):
        package = OpenWrtPackage("hello", path=self.local)
        self.assertEqual(package.kind, "manual")
        self.assertTrue(package.is_local())
        self.assertFalse(package.is_local_override())
        self.assertEqual(package.expected_source(), "package/hello/Makefile")
        self.assertEqual(package.resolve(make_index([])).status, "local")

    def test_local_override_expected_source(self):
        package = OpenWrtPackage("hello", path=self.local, override=True)
        self.assertTrue(package.is_local_override())
        self.assertEqual(
            package.expected_source(),
            "package/feeds/openwrt_local/hello/Makefile",
        )
        self.assertEqual(package.resolve(make_index([])).status, "local-feed")

    def test_auto_with_override_is_invalid(self):
        with self.assertRaises(ValueError):
            OpenWrtPackage("x", override=True)

    def test_mutually_exclusive_declarations(self):
        with self.assertRaises(ValueError):
            OpenWrtPackage(
                "x", PackageSourceCode().fetchFromGit("https://e/x.git"), path=self.local
            )
        with self.assertRaises(ValueError):
            OpenWrtPackage(
                "x", PackageSourceCode().fetchFromGit("https://e/x.git"), feed="luci"
            )
        with self.assertRaises(ValueError):
            OpenWrtPackage("x", path=self.local, feed="luci")

    def test_path_must_exist(self):
        with self.assertRaises(ValueError):
            OpenWrtPackage("x", path=os.path.join(self.tmp, "missing"))

    def test_empty_src_is_invalid(self):
        with self.assertRaises(ValueError):
            OpenWrtPackage("x", PackageSourceCode())

    def test_package_config_is_stored(self):
        package = OpenWrtPackage("zlib", config="CONFIG_ZLIB_X=y\n")
        self.assertEqual(package.config, "CONFIG_ZLIB_X=y\n")

    def test_package_config_must_be_a_string(self):
        with self.assertRaises(TypeError):
            OpenWrtPackage("zlib", config=1)  # type: ignore[arg-type]

    def test_from_feed(self):
        group = OpenWrtPackage.from_feed("luci", ["luci", "luci-ssl"])
        self.assertIsInstance(group, FeedPackages)
        self.assertEqual(group.names, ["luci", "luci-ssl"])
        expanded = group.expand()
        self.assertEqual([pkg.name for pkg in expanded], ["luci", "luci-ssl"])
        self.assertTrue(all(pkg.feed == "luci" for pkg in expanded))

    def test_from_feed_validation(self):
        with self.assertRaises(ValueError):
            OpenWrtPackage.from_feed("luci", [])
        with self.assertRaises(ValueError):
            OpenWrtPackage.from_feed("luci", ["luci", "luci"])
        with self.assertRaises(ValueError):
            OpenWrtPackage.from_feed("openwrt_local", ["x"])
        with self.assertRaises(ValueError):
            OpenWrtPackage.from_feed("luci", "luci")  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
