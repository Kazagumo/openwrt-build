"""Example: Airpi AP3000M (mediatek/filogic).

The vendor overlay and patches are not part of this phase yet; the commented
lines show where they will be attached once the assets exist.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib.executor import callBuildTarget
from lib.openwrt import Feed, OpenWrt, OpenWrtPackage
from lib.package import PackageSourceCode

OPENWRT_REV = "19a15f9c3929a5b9785009dfffb4dc418d637a49"

firmware = OpenWrt(
    src=PackageSourceCode().fetchFromGithub(
        owner="openwrt",
        repo="openwrt",
        dest="openwrt",
        rev=OPENWRT_REV,
    ),
    target="mediatek",
    subtarget="filogic",
    profile="Airpi AP3000M",
    feeds=(
        Feed("packages", "https://git.openwrt.org/feed/packages.git"),
        Feed("luci", "https://git.openwrt.org/project/luci.git"),
        Feed.local("vendor","./vendor")
    ),
    packages=(
        OpenWrtPackage("dropbear"),
        OpenWrtPackage.from_feed("luci", ["luci", "luci-ssl"]),
        # Vendor files and patches (assets not present yet):
        # src=... .copyFiles(source=os.path.abspath("Vendor"), dest="openwrt")
        #         .applyPatches(patch=os.path.abspath("Patches"), dest="openwrt")
        # Local package overriding a core package:
        # OpenWrtPackage("dropbear", path="Vendor/dropbear", override=True),
    ),
)


if __name__ == "__main__":
    raise SystemExit(callBuildTarget(firmware))
