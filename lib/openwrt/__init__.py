"""OpenWrt-specific build model."""

from .feeds import Feed, Feeds, LOCAL_FEED, PackageEntry, PackageIndex
from .package import FeedPackages, OpenWrtPackage, PackageResolution
from .target import OpenWrt, validate_packages

__all__ = [
    "Feed",
    "FeedPackages",
    "Feeds",
    "LOCAL_FEED",
    "OpenWrt",
    "OpenWrtPackage",
    "PackageEntry",
    "PackageIndex",
    "PackageResolution",
    "validate_packages",
]
