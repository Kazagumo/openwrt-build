"""Manage OpenWrt feeds: config generation, update, install and indexes."""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from typing import Iterable, Optional

from lib.arguments import ArgumentValidator
from lib.build import BUILD_SUCCESS, BuildResult
from lib.tools import make as make_tools
from lib.tools import run as run_tools
from lib.tools.git import current_branch, head_commit, switch_branch

log = logging.getLogger("openwrt-build")

LOCAL_FEED = "openwrt_local"

_FEED_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")
_CONF_LINE_RE = re.compile(
    r"^\s*src-([\w-]+)((?:\s+--\w+(?:=\S+)?)*)\s+([A-Za-z0-9_]+)(?:\s+(\S.*))?$"
)
_COMMIT_RE = re.compile(r"^(?P<base>.+)\^(?P<commit>[0-9a-fA-F]{7,40})$")

UPDATE_TIMEOUT = 1800
INSTALL_TIMEOUT = 1800


def _validate_feed_name(name: str, *, allow_local: bool = True) -> str:
    name = ArgumentValidator().validate(
        name,
        "feed name",
        str,
        non_empty=True,
        pattern=_FEED_NAME_RE,
    )
    if not allow_local and name == LOCAL_FEED:
        raise ValueError(f"feed name {LOCAL_FEED!r} is reserved")
    return name


class Feed:
    """A feed declared by a recipe and written into feeds.conf.

    ``type="src-git"`` (default) declares a remote git feed; a commit may be
    supplied to pin it, or a branch may be selected.  ``type="src-link"``
    imports a local directory as a feed (no commit/branch), which is useful for
    out-of-tree feeds.  The directory is validated when ``feeds.conf`` is
    written, so an earlier build step may create it first.
    """

    def __init__(
        self,
        name: str,
        url: str,
        *,
        commit: str = "",
        branch: str = "",
        type: str = "src-git",
    ) -> None:
        validator = ArgumentValidator()
        self.name = _validate_feed_name(name, allow_local=False)
        validator.validate(
            type, "feed type", str, choices=("src-git", "src-link")
        )
        validator.validate(
            url, "feed source", str, non_empty=True, pattern=r"\S+"
        )
        if commit and branch:
            raise ValueError("commit and branch are mutually exclusive")

        if type == "src-link":
            if commit:
                raise ValueError("commit is not supported for src-link feeds")
            if branch:
                raise ValueError("branch is not supported for src-link feeds")
            # The directory may be produced by an earlier build step (for
            # example a separately prepared local feed).  Existence is checked
            # when feeds.conf is written, not at declaration time.
            path = validator.validate(
                url, "feed path", str, non_empty=True
            )
            self.url = os.path.abspath(path)
            self.commit = ""
            self.branch = ""
            self.type = type
            return

        validator.validate(
            commit, "commit", str, pattern=r"[0-9a-fA-F]{7,40}"
        )
        validator.validate(
            branch,
            "branch",
            str,
            pattern=r"(?!-)(?!.*\.\.)[^\s;^:*?\[\\~\0]+",
        )
        self.url = url
        self.commit = commit
        self.branch = branch
        self.type = type

    @classmethod
    def local(cls, name: str, path: str) -> "Feed":
        """Import a local directory as a ``src-link`` feed."""
        return cls(name, path, type="src-link")

    @property
    def is_local(self) -> bool:
        return self.type == "src-link"

    def conf_line(self) -> str:
        source = self.url
        if self.branch:
            source = f"{source};{self.branch}"
        elif self.commit:
            source = f"{source}^{self.commit}"
        return f"{self.type} {self.name} {source}"

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"Feed({self.name!r}, {self.url!r}, type={self.type!r}, "
            f"commit={self.commit!r}, branch={self.branch!r})"
        )


def _feed_from_source(source: str) -> Optional[str]:
    match = re.match(r"^(?:package/)?feeds/([^/]+)/", source)
    if match:
        return match.group(1)
    return None


class PackageLookupError(ValueError):
    """A declared package is missing, ambiguous or in the wrong feed."""


def _parse_provides(text: str) -> tuple[str, ...]:
    """Return real package names from a ``Provides:`` field.

    OpenWrt uses ``@name`` entries for ABI version markers; those are not
    installable package names and are ignored.
    """
    names: list[str] = []
    for token in text.split():
        token = token.strip()
        if not token or token.startswith("@"):
            continue
        if any(character in token for character in "()=<>"):
            continue
        if token not in names:
            names.append(token)
    return tuple(names)


@dataclass(frozen=True)
class PackageEntry:
    name: str
    source_makefile: str
    feed: Optional[str]
    provides: tuple[str, ...] = ()
    build_variant: str = ""
    default_variant: str = ""

    @property
    def is_core(self) -> bool:
        return self.feed is None


class PackageIndex:
    """Package names parsed from tmp/.packageinfo or feeds/<feed>.index."""

    def __init__(self) -> None:
        self.entries: dict[str, list[PackageEntry]] = {}
        self.provides: dict[str, list[PackageEntry]] = {}

    @classmethod
    def load(cls, path: str) -> "PackageIndex":
        index = cls()
        source: Optional[str] = None
        fields: Optional[dict[str, object]] = None

        def flush() -> None:
            nonlocal fields
            if fields is None:
                return
            name = fields.get("name")
            source_makefile = fields.get("source")
            if name and source_makefile:
                index._append(
                    PackageEntry(
                        name=str(name),
                        source_makefile=str(source_makefile),
                        feed=_feed_from_source(str(source_makefile)),
                        provides=tuple(fields.get("provides") or ()),
                        build_variant=str(fields.get("build_variant") or ""),
                        default_variant=str(
                            fields.get("default_variant") or ""
                        ),
                    )
                )
            fields = None

        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for raw in handle:
                line = raw.rstrip("\n")
                if line.startswith("Source-Makefile:"):
                    flush()
                    source = line.split(":", 1)[1].strip()
                    continue
                if line.startswith("Package:"):
                    flush()
                    name = line.split(":", 1)[1].strip()
                    if not name or not source:
                        continue
                    fields = {
                        "name": name,
                        "source": source,
                        "provides": (),
                        "build_variant": "",
                        "default_variant": "",
                    }
                    continue
                if fields is None:
                    continue
                if line.startswith("Provides:"):
                    fields["provides"] = _parse_provides(
                        line.split(":", 1)[1]
                    )
                elif line.startswith("Build-Variant:"):
                    fields["build_variant"] = line.split(":", 1)[1].strip()
                elif line.startswith("Default-Variant:"):
                    fields["default_variant"] = line.split(":", 1)[1].strip()
                elif line.startswith("@@"):
                    flush()
        flush()
        return index

    def _append(self, entry: PackageEntry) -> None:
        self.entries.setdefault(entry.name, []).append(entry)
        for virtual in entry.provides:
            self.provides.setdefault(virtual, []).append(entry)

    def find(self, name: str) -> tuple[PackageEntry, ...]:
        return tuple(self.entries.get(name, ()))

    def providers(self, name: str) -> tuple[PackageEntry, ...]:
        """Return canonical packages that provide the virtual ``name``."""
        return tuple(self.provides.get(name, ()))

    def select(
        self, name: str, *, feed: Optional[str] = None
    ) -> PackageEntry:
        """Resolve a declared package to one concrete package entry.

        ``feed=None`` is used for bare names (core or any installed feed).
        A virtual package with several providers is accepted only when all
        providers share one source Makefile; OpenWrt then installs that one
        source and every variant becomes available.  In that case a declared
        default variant wins, otherwise the first provider in index order is
        returned.
        """
        canonical = tuple(
            entry
            for entry in self.entries.get(name, ())
            if feed is None or entry.feed == feed
        )
        if len(canonical) > 1:
            raise PackageLookupError(
                f"package {name!r} is duplicated in feed {feed!r}: "
                + ", ".join(entry.source_makefile for entry in canonical)
            )
        if canonical:
            return canonical[0]

        providers = tuple(
            entry
            for entry in self.provides.get(name, ())
            if feed is None or entry.feed == feed
        )
        if not providers:
            known = tuple(self.entries.get(name, ())) + tuple(
                self.provides.get(name, ())
            )
            if feed is not None and known:
                locations = sorted(
                    entry.feed or "core" for entry in known
                )
                raise PackageLookupError(
                    f"package {name!r} is not in feed {feed!r} "
                    f"(found in: {', '.join(locations)})"
                )
            raise PackageLookupError(
                f"package {name!r} is not present in the package index"
            )

        if len(providers) == 1:
            return providers[0]

        sources = {entry.source_makefile for entry in providers}
        if len(sources) > 1:
            raise PackageLookupError(
                f"package {name!r} is provided by multiple sources: "
                + ", ".join(entry.name for entry in providers)
                + "; declare a concrete package name"
            )

        defaults = [
            entry
            for entry in providers
            if entry.default_variant
            and entry.build_variant == entry.default_variant
        ]
        if len(defaults) == 1:
            return defaults[0]
        return providers[0]

    def duplicates(self) -> dict[str, tuple[PackageEntry, ...]]:
        return {
            name: tuple(entries)
            for name, entries in self.entries.items()
            if len(entries) > 1
        }


class Feeds:
    """Feed management rooted at an OpenWrt source tree."""

    def __init__(
        self,
        openwrt_root: str,
        workspace: str,
        declared: Iterable[Feed] = (),
    ) -> None:
        validator = ArgumentValidator()
        self.openwrt_root = os.path.abspath(
            validator.validate(
                openwrt_root, "openwrt root", str, non_empty=True
            )
        )
        self.workspace = os.path.abspath(
            validator.validate(
                workspace, "workspace", str, non_empty=True
            )
        )
        declared = validator.validate(
            list(declared),
            "feed declarations",
            list,
            item=Feed,
            error=TypeError,
        )
        self.declared = tuple(declared)
        names = validator.validate(
            [feed.name for feed in self.declared],
            "feed names",
            list,
            item=str,
            unique=True,
        )
        if LOCAL_FEED in names:
            raise ValueError(f"feed name {LOCAL_FEED!r} is reserved")

    # -- configuration -------------------------------------------------
    def _conf_source(self) -> Optional[str]:
        for candidate in ("feeds.conf", "feeds.conf.default"):
            path = os.path.join(self.openwrt_root, candidate)
            if os.path.isfile(path):
                return path
        return None

    def configured_feeds(self) -> dict[str, str]:
        """Return {feed name: source} from feeds.conf (or its default)."""
        path = self._conf_source()
        if path is None:
            return {}
        result: dict[str, str] = {}
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for raw in handle:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if not line.startswith("src-"):
                    continue
                match = _CONF_LINE_RE.match(line)
                if not match:
                    continue
                result[match.group(3)] = match.group(4) or ""
        return result

    def write_conf(self, local_feed_dir: Optional[str] = None) -> BuildResult:
        """Write feeds.conf from declarations, preserving defaults if none."""
        for feed in self.declared:
            if feed.is_local and not os.path.isdir(feed.url):
                return BuildResult.fatal(
                    f"local feed {feed.name!r} path does not exist: "
                    f"{feed.url}"
                )

        lines: list[str] = []
        if self.declared:
            lines.extend(feed.conf_line() for feed in self.declared)
        else:
            path = self._conf_source()
            if path is not None:
                with open(path, "r", encoding="utf-8", errors="replace") as handle:
                    for raw in handle:
                        line = raw.strip()
                        if not line.startswith("src-"):
                            continue
                        match = _CONF_LINE_RE.match(line)
                        # Never carry a stale generated local feed forward.
                        if match and match.group(3) == LOCAL_FEED:
                            continue
                        lines.append(line)

        if local_feed_dir is not None:
            local_feed_dir = os.path.abspath(local_feed_dir)
            if any(ch.isspace() for ch in local_feed_dir):
                return BuildResult.fatal(
                    f"local feed path contains whitespace: {local_feed_dir!r}"
                )
            lines.append(f"src-link {LOCAL_FEED} {local_feed_dir}")

        if not lines:
            # Nothing to configure.  If a previous run left a feeds.conf with
            # only a stale openwrt_local link, rewrite it as an empty config
            # instead of carrying the stale feed forward.
            if self._conf_source() is None:
                return BuildResult.success()

        target = os.path.join(self.openwrt_root, "feeds.conf")
        tmp = target + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                handle.write("# generated by openwrt-build\n")
                for line in lines:
                    handle.write(line + "\n")
            os.replace(tmp, target)
        except OSError as exc:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return BuildResult.fatal(f"cannot write {target}: {exc}")
        return BuildResult.success()

    # -- commands ------------------------------------------------------
    def _script(self) -> str:
        return os.path.join(self.openwrt_root, "scripts", "feeds")

    def switch_branches(self) -> BuildResult:
        """Switch existing feed checkouts to their declared branches.

        Missing repositories are left alone: ``scripts/feeds update`` clones
        them with the ``;branch`` syntax from feeds.conf.
        """
        for feed in self.declared:
            if not feed.branch:
                continue
            repo = os.path.join(self.openwrt_root, "feeds", feed.name)
            if not os.path.exists(repo):
                log.info(
                    "feed %s is not checked out yet; update will clone "
                    "branch %s",
                    feed.name,
                    feed.branch,
                )
                continue
            result = switch_branch(repo, feed.branch)
            if result.result != BUILD_SUCCESS:
                return result
            log.info("feed %s switched to branch %s", feed.name, feed.branch)
        return BuildResult.success()

    def update(self) -> BuildResult:
        """Update every feed listed in feeds.conf (including unused ones)."""
        script = self._script()
        if not os.path.isfile(script):
            return BuildResult.fatal(f"{script} does not exist")
        switched = self.switch_branches()
        if switched.result != BUILD_SUCCESS:
            return switched
        proc = run_tools.run(
            [script, "update", "-a"],
            cwd=self.openwrt_root,
            timeout=UPDATE_TIMEOUT,
            operation="feeds update",
        )
        if proc.returncode != 0:
            detail = run_tools.error_detail(proc, "feeds update -a")
            if proc.returncode == run_tools.RETURNCODE_MISSING:
                return BuildResult.fatal(detail)
            return BuildResult.recoverable(detail)
        return BuildResult.success()

    def verify_commits(self) -> BuildResult:
        """Check pinned commits and declared branches of checked-out feeds."""
        for feed, source in self.configured_feeds().items():
            match = _COMMIT_RE.match(source)
            if not match:
                continue
            expected = match.group("commit")
            repo = os.path.join(self.openwrt_root, "feeds", feed)
            if not os.path.isdir(repo):
                return BuildResult.fatal(
                    f"feed {feed!r} is not checked out at {repo}"
                )
            actual = head_commit(repo)
            if actual is None:
                return BuildResult.fatal(f"cannot read HEAD of feed {feed!r}")
            if not actual.lower().startswith(expected.lower()):
                return BuildResult.fatal(
                    f"feed {feed!r} is at {actual}, expected {expected}"
                )

        for feed in self.declared:
            if not feed.branch:
                continue
            repo = os.path.join(self.openwrt_root, "feeds", feed.name)
            if not os.path.isdir(repo):
                return BuildResult.fatal(
                    f"feed {feed.name!r} is not checked out at {repo}"
                )
            actual = current_branch(repo)
            if actual is None:
                return BuildResult.fatal(
                    f"cannot read branch of feed {feed.name!r}"
                )
            if actual != feed.branch:
                return BuildResult.fatal(
                    f"feed {feed.name!r} is on branch {actual!r}, "
                    f"expected {feed.branch!r}"
                )
        return BuildResult.success()

    def available(self, feed: str) -> PackageIndex:
        """Return the package index of a feed after ``feeds update``."""
        _validate_feed_name(feed)
        path = os.path.join(self.openwrt_root, "feeds", f"{feed}.index")
        if not os.path.isfile(path):
            raise FileNotFoundError(f"feed index {path} does not exist")
        return PackageIndex.load(path)

    def check_install(
        self, feed: str, packages: Iterable[str]
    ) -> list[str]:
        """Return every reason the requested feed packages cannot install.

        The check is deliberately non-destructive and collects all problems
        instead of stopping at the first one, so a recipe with several stale
        names gets one complete diagnostic.
        """
        _validate_feed_name(feed)
        try:
            index = self.available(feed)
        except FileNotFoundError as exc:
            return [str(exc)]

        problems: list[str] = []
        for name in packages:
            try:
                entry = index.select(name, feed=feed)
            except PackageLookupError as exc:
                problems.append(f"feed {feed!r}: {exc}")
                continue
            if entry.name != name:
                log.info(
                    "package %s from feed %s is virtual; provider is %s",
                    name,
                    feed,
                    entry.name,
                )
        return problems

    def install(
        self,
        feed: str,
        packages: Iterable[str],
        *,
        override: bool = False,
    ) -> BuildResult:
        """Install several packages from one feed with one command."""
        _validate_feed_name(feed)
        names = list(packages)
        if not names:
            return BuildResult.fatal(f"no packages requested for feed {feed!r}")
        if any(not name or "/" in name or name.startswith("-") for name in names):
            return BuildResult.fatal(f"invalid package name in {names!r}")

        script = self._script()
        if not os.path.isfile(script):
            return BuildResult.fatal(f"{script} does not exist")

        problems = self.check_install(feed, names)
        if problems:
            return BuildResult.fatal("; ".join(problems))

        command = [script, "install"]
        if override:
            command.append("-f")
        command.extend(["-p", feed, *names])
        proc = run_tools.run(
            command,
            cwd=self.openwrt_root,
            timeout=INSTALL_TIMEOUT,
            operation=f"feeds install {feed}",
        )
        if proc.returncode != 0:
            return BuildResult.fatal(
                run_tools.error_detail(proc, f"feeds install {feed}")
            )
        return BuildResult.success()

    def prepare_tmpinfo(self) -> BuildResult:
        """Regenerate tmp/.packageinfo for the current source tree."""
        proc = make_tools.run_make(self.openwrt_root, "prepare-tmpinfo")
        if proc.returncode != 0:
            return BuildResult.fatal(
                run_tools.error_detail(proc, "make -s prepare-tmpinfo")
            )
        return BuildResult.success()

    def packageinfo(self) -> PackageIndex:
        path = os.path.join(self.openwrt_root, "tmp", ".packageinfo")
        if not os.path.isfile(path):
            raise FileNotFoundError(
                f"{path} does not exist; make -s prepare-tmpinfo did not run"
            )
        return PackageIndex.load(path)
