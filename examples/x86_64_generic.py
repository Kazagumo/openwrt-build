"""Example: generic x86/64 OpenWrt target used for development."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib.executor import main
from lib.openwrt import Feed, OpenWrt, OpenWrtPackage
from lib.package import PackageSourceCode

OPENWRT_REV = "a25fb079b1463cd5d7d69c6d9a1c28d873291ebb"
HERE = os.path.dirname(os.path.abspath(__file__))

firmware = OpenWrt(
    src=PackageSourceCode().fetchFromGithub(
        owner="openwrt",
        repo="openwrt",
        rev=OPENWRT_REV,
    ),
    target="x86",
    subtarget="64",
    profile="Generic",
    feeds=(
        # This feed is not referenced by any package but is still updated.
        Feed("packages", "https://git.openwrt.org/feed/packages.git"),
        Feed("luci", "https://git.openwrt.org/project/luci.git"),
        # Import a local directory as a src-link feed:
        Feed.local("myfeed", os.path.join(HERE, "local-feed")),
        # Pin a feed to a commit:
        # Feed("luci", "https://git.openwrt.org/project/luci.git", commit="<40-hex>"),
    ),
    packages=(
        OpenWrtPackage("dropbear"),
        OpenWrtPackage.from_feed (
            feed = "luci",
            packages = [
                "luci",
                "luci-ssl"
                ]
            ),
        OpenWrtPackage("hello", path=os.path.join(HERE, "packages/hello")),
        OpenWrtPackage("hello2", feed="myfeed"),
        # Local package overriding a core package (installed from the
        # generated openwrt_local src-link feed):
        # OpenWrtPackage("dropbear", path="examples/packages/dropbear", override=True),
    ),
)


if __name__ == "__main__":
    raise SystemExit(main(firmware))
