"""Example: generic x86/64 OpenWrt target used for development."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib.executor import callBuildTarget
from lib.openwrt import Feed, OpenWrt, OpenWrtPackage
from lib.package import PackageSourceCode

OPENWRT_REV = "a25fb079b1463cd5d7d69c6d9a1c28d873291ebb"
dirpath = os.path.dirname(os.path.abspath(__file__))

firmware = OpenWrt(
    src=PackageSourceCode() \
        .fetchFromGithub (
            owner="openwrt",
            repo="openwrt",
            rev=OPENWRT_REV,
        ) \
        .copyFiles (
            source = os.path.join(dirpath, "x86_64_generic.py"),
            dest="test"
        ),
    target="x86",
    subtarget="64",
    profile="Generic",
    config=PackageSourceCode() \
        .fetchUrl (
            url = "https://archive.openwrt.org/releases/25.12.5/targets/x86/64/config.buildinfo",
            sha256 = "9092f5ba1fe29a6710df60ffff57893d994581d83aa8be530176b59127ce0685"
        ),
    # Stage a seed config in the OpenWrt root (fetchUrl only downloads):
    # config=PackageSourceCode().fetchUrl(
    #     "https://example.com/x86_64_generic_defconfig",
    #     filename="defconfig",
    # ),
    feeds=(
        # This feed is not referenced by any package but is still updated.
        Feed("packages", "https://git.openwrt.org/feed/packages.git"),
        Feed("luci", "https://git.openwrt.org/project/luci.git"),
        # Import a local directory as a src-link feed:
        Feed.local("myfeed", os.path.join(dirpath, "local-feed")),
        # Pin a feed to a commit:
        # Feed("luci", "https://git.openwrt.org/project/luci.git", commit="<40-hex>"),
    ),
    packages=(
        OpenWrtPackage("dropbear"),
        OpenWrtPackage.from_feed("luci", ["luci", "luci-ssl"]),
        OpenWrtPackage("hello", path=os.path.join(dirpath, "packages/hello")),
        OpenWrtPackage("hello2", feed="myfeed"),
        # Local package overriding a core package (installed from the
        # generated openwrt_local src-link feed):
        # OpenWrtPackage("dropbear", path="examples/packages/dropbear", override=True),
    ),
)


if __name__ == "__main__":
    raise SystemExit(callBuildTarget(firmware))
