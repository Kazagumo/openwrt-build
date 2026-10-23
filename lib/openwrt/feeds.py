"""Manage OpenWrt feeds: config generation, update, install and indexes."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import Iterable, Optional

from lib.build import BuildResult
from lib.tools.git import head_commit

LOCAL_FEED = "openwrt_local"

_FEED_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")
_CONF_LINE_RE = re.compile(
    r"^\s*src-([\w-]+)((?:\s+--\w+(?:=\S+)?)*)\s+([A-Za-z0-9_]+)(?:\s+(\S.*))?$"
)
_COMMIT_RE = re.compile(r"^(?P<base>.+)\^(?P<commit>[0-9a-fA-F]{7,40})$")

UPDATE_TIMEOUT = 1800
PREPARE_TIMEOUT = 1800
INSTALL_TIMEOUT = 1800


def _validate_feed_name(name: str, *, allow_local: bool = True) -> str:
    if not name or not isinstance(name, str):
        raise ValueError("feed name must not be empty")
    if not _FEED_NAME_RE.match(name):
        raise ValueError(f"invalid feed name {name!r}")
    if not allow_local and name == LOCAL_FEED:
        raise ValueError(f"feed name {LOCAL_FEED!r} is reserved")
    return name


class Feed:
    """A feed declared by a recipe and written into feeds.conf.

    ``type="src-git"`` (default) declares a remote git feed; a commit may be
    supplied to pin it.  ``type="src-link"`` imports an existing local
    directory as a feed (no commit), which is useful for out-of-tree feeds.
    """

    def __init__(
        self,
        name: str,
        url: str,
        *,
        commit: str = "",
        type: str = "src-git",
    ) -> None:
        self.name = _validate_feed_name(name, allow_local=False)
        if type not in ("src-git", "src-link"):
            raise ValueError(
                f"unsupported feed type {type!r} (use src-git or src-link)"
            )
        if not url or any(ch.isspace() for ch in url):
            raise ValueError(f"invalid feed source {url!r}")

        if type == "src-link":
            if commit:
                raise ValueError("commit is not supported for src-link feeds")
            path = os.path.abspath(url)
            if not os.path.isdir(path):
                raise ValueError(
                    f"local feed {name!r} path {path!r} is not a directory"
                )
            self.url = path
            self.commit = ""
            self.type = type
            return

        if commit and not re.match(r"^[0-9a-fA-F]{7,40}$", commit):
            raise ValueError(f"invalid commit {commit!r}")
        self.url = url
        self.commit = commit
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
        if self.commit:
            source = f"{source}^{self.commit}"
        return f"{self.type} {self.name} {source}"

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"Feed({self.name!r}, {self.url!r}, type={self.type!r}, "
            f"commit={self.commit!r})"
        )


def _feed_from_source(source: str) -> Optional[str]:
    match = re.match(r"^(?:package/)?feeds/([^/]+)/", source)
    if match:
        return match.group(1)
    return None


@dataclass(frozen=True)
class PackageEntry:
    name: str
    source_makefile: str
    feed: Optional[str]

    @property
    def is_core(self) -> bool:
        return self.feed is None


class PackageIndex:
    """Package names parsed from tmp/.packageinfo or feeds/<feed>.index."""

    def __init__(self) -> None:
        self.entries: dict[str, list[PackageEntry]] = {}

    @classmethod
    def load(cls, path: str) -> "PackageIndex":
        index = cls()
        source: Optional[str] = None
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for raw in handle:
                line = raw.rstrip("\n")
                if line.startswith("Source-Makefile:"):
                    source = line.split(":", 1)[1].strip()
                    continue
                if line.startswith("Package:") and source:
                    name = line.split(":", 1)[1].strip()
                    if not name:
                        continue
                    index._append(
                        PackageEntry(
                            name=name,
                            source_makefile=source,
                            feed=_feed_from_source(source),
                        )
                    )
        return index

    def _append(self, entry: PackageEntry) -> None:
        self.entries.setdefault(entry.name, []).append(entry)

    def find(self, name: str) -> tuple[PackageEntry, ...]:
        return tuple(self.entries.get(name, ()))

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
        self.openwrt_root = os.path.abspath(openwrt_root)
        self.workspace = os.path.abspath(workspace)
        self.declared = tuple(declared)
        names = [feed.name for feed in self.declared]
        if len(names) != len(set(names)):
            raise ValueError("duplicate feed declarations")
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

    def _run(
        self,
        args: list[str],
        *,
        timeout: int,
        operation: str,
    ) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                args,
                cwd=self.openwrt_root,
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
        except OSError as exc:
            return subprocess.CompletedProcess(args, 127, "", str(exc))
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(
                args, 124, "", f"{operation} timed out after {timeout}s"
            )

    @staticmethod
    def _detail(proc: subprocess.CompletedProcess[str], operation: str) -> str:
        output = (proc.stderr or "").strip() or (proc.stdout or "").strip()
        output = " ".join(output.split())
        if len(output) > 800:
            output = "..." + output[-797:]
        if proc.returncode == 127:
            return f"{operation} failed: executable not available ({output})"
        if not output:
            return f"{operation} failed: exit status {proc.returncode}"
        return f"{operation} failed: exit status {proc.returncode}: {output}"

    def update(self) -> BuildResult:
        """Update every feed listed in feeds.conf (including unused ones)."""
        script = self._script()
        if not os.path.isfile(script):
            return BuildResult.fatal(f"{script} does not exist")
        proc = self._run(
            [script, "update", "-a"],
            timeout=UPDATE_TIMEOUT,
            operation="feeds update",
        )
        if proc.returncode != 0:
            detail = self._detail(proc, "feeds update -a")
            if proc.returncode == 127:
                return BuildResult.fatal(detail)
            return BuildResult.recoverable(detail)
        return BuildResult.success()

    def verify_commits(self) -> BuildResult:
        """Check that every pinned feed is checked out at its commit."""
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
        return BuildResult.success()

    def available(self, feed: str) -> PackageIndex:
        """Return the package index of a feed after ``feeds update``."""
        _validate_feed_name(feed)
        path = os.path.join(self.openwrt_root, "feeds", f"{feed}.index")
        if not os.path.isfile(path):
            raise FileNotFoundError(f"feed index {path} does not exist")
        return PackageIndex.load(path)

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

        try:
            index = self.available(feed)
        except FileNotFoundError as exc:
            return BuildResult.fatal(str(exc))

        for name in names:
            entries = index.find(name)
            if not entries:
                return BuildResult.fatal(
                    f"package {name!r} is not available in feed {feed!r}"
                )
            if len(entries) > 1:
                return BuildResult.fatal(
                    f"package {name!r} is duplicated in feed {feed!r}: "
                    + ", ".join(entry.source_makefile for entry in entries)
                )

        script = self._script()
        if not os.path.isfile(script):
            return BuildResult.fatal(f"{script} does not exist")

        command = [script, "install"]
        if override:
            command.append("-f")
        command.extend(["-p", feed, *names])
        proc = self._run(
            command,
            timeout=INSTALL_TIMEOUT,
            operation=f"feeds install {feed}",
        )
        if proc.returncode != 0:
            return BuildResult.fatal(self._detail(proc, f"feeds install {feed}"))
        return BuildResult.success()

    def prepare_tmpinfo(self) -> BuildResult:
        """Regenerate tmp/.packageinfo for the current source tree.

        OpenWrt requires GNU make >= 4.  macOS ships an old ``/usr/bin/make``,
        so prefer ``gmake`` when it is installed (the same rule
        ``scripts/feeds`` uses).
        """
        make = shutil.which("gmake") or shutil.which("make")
        if make is None:
            return BuildResult.fatal("GNU make is not available")
        proc = self._run(
            [make, "-s", "prepare-tmpinfo"],
            timeout=PREPARE_TIMEOUT,
            operation="make -s prepare-tmpinfo",
        )
        if proc.returncode != 0:
            return BuildResult.fatal(
                self._detail(proc, "make -s prepare-tmpinfo")
            )
        return BuildResult.success()

    def packageinfo(self) -> PackageIndex:
        path = os.path.join(self.openwrt_root, "tmp", ".packageinfo")
        if not os.path.isfile(path):
            raise FileNotFoundError(
                f"{path} does not exist; make -s prepare-tmpinfo did not run"
            )
        return PackageIndex.load(path)
