"""OpenWrt software packages: core, feed, and local (src/path) packages."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from lib.arguments import ArgumentValidator
from lib.package import Package, PackageSourceCode

from .feeds import (
    LOCAL_FEED,
    PackageIndex,
    PackageLookupError,
    _validate_feed_name,
)

_PACKAGE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]*$")


def _validate_package_name(name: str) -> str:
    return ArgumentValidator().validate(
        name,
        "package name",
        str,
        non_empty=True,
        pattern=_PACKAGE_NAME_RE,
    )


def _validate_openwrt_package_args(
    name: str,
    src: Optional[PackageSourceCode],
    *,
    feed: Optional[str],
    path: Optional[str],
    override: bool,
    config: str,
    output: str,
) -> tuple[str, Optional[PackageSourceCode], Optional[str]]:
    """Validate ``OpenWrtPackage`` arguments and normalize the source.

    Returns ``(name, src, feed)``; a ``path`` is turned into a copy action so
    the constructor only has to assign the result.
    """
    validator = ArgumentValidator()
    validator.validate(override, "override", bool)
    validator.validate(config, "config", str, error=TypeError)
    validator.validate(output, "output", str, error=TypeError)

    provided = sum(value is not None for value in (src, path, feed))
    if provided > 1:
        raise ValueError(
            f"package {name!r}: src, path and feed are mutually exclusive"
        )

    src = validator.validate(
        src, "src", PackageSourceCode, optional=True, error=TypeError
    )
    if path is not None:
        path_abs = validator.validate(path, "path", str, directory=True)
        src = PackageSourceCode().copyFiles(source=path_abs, dest="")
    if feed is not None:
        feed = _validate_feed_name(feed, allow_local=False)

    if src is not None and not src.getActions():
        raise ValueError(f"package {name!r}: src has no actions")

    name = _validate_package_name(name)
    if src is None and path is None and feed is None and override:
        raise ValueError(
            f"package {name!r}: override requires src, path or feed"
        )
    return name, src, feed


def _validate_feed_packages_args(
    feed: str,
    packages: list[str],
    *,
    override: bool,
) -> tuple[str, list[str]]:
    """Validate ``FeedPackages`` arguments; return normalized copies."""
    validator = ArgumentValidator()
    feed = _validate_feed_name(feed, allow_local=False)
    packages = list(
        validator.validate(
            packages,
            f"packages for feed {feed!r}",
            list,
            item=str,
            non_empty=True,
            unique=True,
        )
    )
    for name in packages:
        _validate_package_name(name)
    validator.validate(override, "override", bool)
    return feed, packages


@dataclass(frozen=True)
class PackageResolution:
    status: str          # local / local-feed / core / feed / collision / missing
    location: str = ""
    detail: str = ""


class OpenWrtPackage(Package):
    """A package that must appear in OpenWrt's package index."""

    @classmethod
    def from_feed(
        cls,
        feed: str,
        packages: list[str],
        *,
        override: bool = False,
    ) -> "FeedPackages":
        return FeedPackages(feed, packages, override=override)

    def __init__(
        self,
        name: str,
        src: Optional[PackageSourceCode] = None,
        *,
        feed: Optional[str] = None,
        path: Optional[str] = None,
        override: bool = False,
        config: str = "",
        output: str = "",
    ) -> None:
        if isinstance(output, str):
            output = output.strip()
        name, src, feed = _validate_openwrt_package_args(
            name,
            src,
            feed=feed,
            path=path,
            override=override,
            config=config,
            output=output,
        )
        super().__init__(name, src)

        self.feed = feed
        self.path = path
        self.override = override
        self.config = config
        self.output = output

    @property
    def kind(self) -> str:
        if self.path is not None:
            return "manual"
        if self.src is not None:
            return "source"
        if self.feed is not None:
            return "feed"
        return "auto"

    def is_local(self) -> bool:
        return self.kind in ("source", "manual")

    def is_local_override(self) -> bool:
        return self.is_local() and self.override

    def expected_source(self) -> Optional[str]:
        """Return the Source-Makefile this package must resolve to."""
        if self.kind == "manual" or self.kind == "source":
            if self.override:
                return f"package/feeds/{LOCAL_FEED}/{self.name}/Makefile"
            return f"package/{self.name}/Makefile"
        return None

    def config_name(self, index: PackageIndex) -> str:
        """Return the concrete ``CONFIG_PACKAGE_<name>`` symbol to select."""
        if self.is_local():
            return self.name
        entry = index.select(
            self.name,
            feed=self.feed if self.kind == "feed" else None,
        )
        return entry.name

    def resolve(self, index: PackageIndex) -> PackageResolution:
        if self.is_local():
            status = "local-feed" if self.override else "local"
            expected = self.expected_source() or ""
            return PackageResolution(status, location=expected)

        entries = index.find(self.name)
        if len(entries) > 1:
            return PackageResolution(
                "collision",
                detail=", ".join(entry.source_makefile for entry in entries),
            )

        if entries:
            entry = entries[0]
        else:
            providers = tuple(
                candidate
                for candidate in index.providers(self.name)
                if self.kind != "feed" or candidate.feed == self.feed
            )
            if not providers:
                return PackageResolution("missing")
            if len({item.source_makefile for item in providers}) > 1:
                return PackageResolution(
                    "collision",
                    detail=", ".join(item.name for item in providers),
                )
            try:
                entry = index.select(
                    self.name,
                    feed=self.feed if self.kind == "feed" else None,
                )
            except PackageLookupError:
                return PackageResolution("missing")

        if entry.feed is None:
            if self.kind == "feed":
                return PackageResolution("collision", location=entry.source_makefile)
            return PackageResolution("core", location=entry.source_makefile)

        if self.kind == "feed" and entry.feed != self.feed:
            return PackageResolution("collision", location=entry.source_makefile)
        if self.kind not in ("feed", "auto"):
            return PackageResolution("collision", location=entry.source_makefile)
        return PackageResolution("feed", location=entry.source_makefile)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"OpenWrtPackage({self.name!r}, kind={self.kind!r}, "
            f"feed={self.feed!r}, override={self.override!r})"
        )


class FeedPackages:
    """A declarative group of packages installed from one feed."""

    def __init__(
        self,
        feed: str,
        packages: list[str],
        *,
        override: bool = False,
    ) -> None:
        feed, packages = _validate_feed_packages_args(
            feed, packages, override=override
        )
        self.feed = feed
        self.names = packages
        self.override = override

    def expand(self) -> tuple[OpenWrtPackage, ...]:
        return tuple(
            OpenWrtPackage(name, feed=self.feed, override=self.override)
            for name in self.names
        )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"FeedPackages({self.feed!r}, {self.names!r}, "
            f"override={self.override!r})"
        )
