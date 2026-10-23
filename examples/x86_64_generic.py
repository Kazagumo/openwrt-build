"""Example: generic x86/64 OpenWrt target used for development."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib.executor import main
from lib.openwrt import Feed, OpenWrt, OpenWrtPackage
from lib.package import PackageSourceCode

OPENWRT_REV = "a25fb079b1463cd5d7d69c6d9a1c28d873291ebb"

firmware = OpenWrt(
    src=PackageSourceCode().fetchFromGithub(
        owner="openwrt",
        repo="openwrt",
        dest="openwrt",
        rev=OPENWRT_REV,
    ),
    target="x86",
    subtarget="64",
    profile="Generic",
    feeds=(
        # This feed is not referenced by any package but is still updated.
        Feed("packages", "https://git.openwrt.org/feed/packages.git"),
        Feed("luci", "https://git.openwrt.org/project/luci.git"),
        # Pin a feed to a commit:
        # Feed("luci", "https://git.openwrt.org/project/luci.git", commit="<40-hex>"),
    ),
    packages=(
        OpenWrtPackage("dropbear"),
        OpenWrtPackage.from_feed("luci", "luci", "luci-ssl"),
        OpenWrtPackage("hello", path="examples/packages/hello"),
        # Local package overriding a core package (installed from the
        # generated openwrt_local src-link feed):
        # OpenWrtPackage("dropbear", path="examples/packages/dropbear", override=True),
    ),
)


if __name__ == "__main__":
    raise SystemExit(main(firmware))
