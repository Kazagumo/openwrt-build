"""Declarative source packages: fetch sources/files, copy and patch."""

from __future__ import annotations

import os
import shutil
import tempfile
from typing import Callable, Optional

from lib.build import BUILD_SUCCESS, BuildCtx, BuildResult, Step
from lib.tools.archive import archive_kind, extract_archive
from lib.tools.copy import copy_tree_overlay, remove_path
from lib.tools.download import download_file, filename_from_url
from lib.tools.git import fetch_repo
from lib.tools.patch import apply_patch_file, is_applied, list_patch_files

GithubBase = "https://github.com"


def _relative_dest(dest: str) -> str:
    """Validate a build-relative destination and return it normalized.

    An empty destination means "the current build directory" and normalizes
    to ".".  Absolute paths, paths escaping the build directory and paths
    starting with "-" (which git could mistake for an option) are rejected.
    ``fetchFromGit`` treats an *omitted* destination specially (repository
    name); an explicit empty string keeps the current-build-directory meaning.
    """
    if dest is None:
        dest = ""
    if not isinstance(dest, str):
        raise ValueError(f"dest must be a string, got {type(dest).__name__}")

    if os.path.isabs(dest):
        raise ValueError(f"dest must be a relative path, got {dest!r}")

    normalized = os.path.normpath(dest) if dest else "."
    if normalized in (os.pardir, os.curdir):
        if normalized == os.pardir:
            raise ValueError(
                f"dest must stay inside the build directory, got {dest!r}"
            )
    if normalized.startswith(os.pardir + os.sep):
        raise ValueError(
            f"dest must stay inside the build directory, got {dest!r}"
        )
    if normalized.startswith("-"):
        raise ValueError(f"dest must not start with '-', got {dest!r}")
    return normalized


def _validate_filename(filename: str) -> str:
    """Validate a local file name for a downloaded file."""
    if not isinstance(filename, str):
        raise ValueError(
            f"filename must be a string, got {type(filename).__name__}"
        )
    if not filename or filename in (os.curdir, os.pardir):
        raise ValueError(f"invalid filename {filename!r}")
    if (
        os.path.basename(filename) != filename
        or os.sep in filename
        or (os.altsep is not None and os.altsep in filename)
        or "\\" in filename
    ):
        raise ValueError(
            f"filename must be a single path component, got {filename!r}"
        )
    if filename.startswith("-") or "\0" in filename:
        raise ValueError(f"invalid filename {filename!r}")
    return filename


def _validate_ref(ref: str) -> str:
    if not ref:
        return ""
    if any(ch.isspace() for ch in ref) or ref.startswith("-"):
        raise ValueError(f"invalid git ref {ref!r}")
    return ref


def _validate_repo_url(url: str) -> str:
    if not url or not isinstance(url, str):
        raise ValueError("repository url must not be empty")
    if any(ch.isspace() for ch in url):
        raise ValueError(f"invalid repository url {url!r}")
    return url


def _repo_dir_name(url: str) -> str:
    """Derive a clone directory from ``url`` the way ``git clone <url>`` does.

    The last path component is used, with a trailing ``.git`` removed.  The
    scp-like syntax ``[user@]host:path/repo`` is handled as well, so
    ``git@github.com:openwrt/openwrt.git`` yields ``openwrt``.
    """
    trimmed = url.rstrip("/")
    name = trimmed.rsplit("/", 1)[-1]
    if ":" in name:
        name = name.rsplit(":", 1)[-1]
    if name.endswith(".git"):
        name = name[: -len(".git")]
    if name in ("", os.curdir, os.pardir):
        raise ValueError(
            f"cannot derive a destination from repository url {url!r}; "
            "pass dest explicitly"
        )
    return name


def _resolve(ctx: BuildCtx, dest: str) -> str:
    if dest == ".":
        return ctx.getBuildDir()
    return os.path.join(ctx.getBuildDir(), dest)


class PackageSourceCode:
    """Builder for a sequence of deferred source preparation actions."""

    def __init__(self) -> None:
        self.__actions: list[Step] = []
        self._dest: Optional[str] = None

    def _add(self, description: str, run: Callable[[BuildCtx], BuildResult]) -> None:
        self.__actions.append(Step(description, run))

    def getActions(self) -> list[Step]:
        return list(self.__actions)

    def getDest(self) -> Optional[str]:
        """Return the primary source tree directory, relative to build_dir."""
        return self._dest

    def fetchFromGit(
        self,
        repo_url: str,
        dest: Optional[str] = None,
        *,
        commit: str = "",
        tag: str = "",
    ) -> "PackageSourceCode":
        """Fetch a git repository at commit (preferred) or tag.

        When ``dest`` is omitted the directory is named after the repository,
        exactly like ``git clone <url>`` without a destination argument.  An
        explicit ``dest=""`` still means "the current build directory" (used
        by local OpenWrt packages).
        """
        url = _validate_repo_url(repo_url)
        if dest is None:
            dest = _repo_dir_name(url)
        dest_rel = _relative_dest(dest)
        ref = _validate_ref(commit or tag)

        def do_fetch(ctx: BuildCtx) -> BuildResult:
            target = _resolve(ctx, dest_rel)
            return fetch_repo(url, target, ref)

        self._add(f"git fetch {url} @ {ref or 'HEAD'} -> {dest_rel}", do_fetch)
        if self._dest is None:
            self._dest = dest_rel
        return self

    def fetchFromGithub(
        self,
        owner: str,
        repo: str,
        dest: Optional[str] = None,
        *,
        rev: str = "",
    ) -> "PackageSourceCode":
        """Fetch ``owner/repo`` from GitHub; ``dest`` defaults to ``repo``."""
        owner = owner.strip("/")
        repo = repo.strip("/")
        if not owner or not repo:
            raise ValueError("github owner and repo must not be empty")
        return self.fetchFromGit(
            f"{GithubBase}/{owner}/{repo}.git",
            dest=dest,
            commit=rev,
            tag=rev,
        )

    def fetchUrl(
        self,
        url: str,
        dest: str = "",
        *,
        filename: str = "",
        sha256: str = "",
    ) -> "PackageSourceCode":
        """Download a single file into dest; the file is never unpacked.

        ``dest`` is a build-relative directory (empty means the current build
        directory).  The local name defaults to the last URL path component
        and can be overridden with ``filename``.
        """
        dest_rel = _relative_dest(dest)
        name = _validate_filename(
            filename if filename else filename_from_url(url)
        )

        def do_download(ctx: BuildCtx) -> BuildResult:
            target_dir = _resolve(ctx, dest_rel)
            return download_file(
                url, os.path.join(target_dir, name), sha256=sha256
            )

        self._add(f"download {url} -> {dest_rel}/{name}", do_download)
        return self

    def fetchFromZip(
        self,
        url: str,
        dest: str = "",
        *,
        sha256: str = "",
    ) -> "PackageSourceCode":
        """Download and extract an archive into dest.

        The format is selected from the URL file name: ``.zip``, ``.tar``,
        ``.tar.gz``/``.tgz`` and ``.tar.xz``/``.txz`` are supported.  The
        archive is downloaded to a temporary directory, extracted there after
        path validation, and the extracted tree is merged into ``dest``.  The
        archive itself is not kept.  The name is historical; tar archives are
        supported as well.
        """
        dest_rel = _relative_dest(dest)
        archive_name = _validate_filename(filename_from_url(url))
        kind = archive_kind(archive_name)

        def do_fetch(ctx: BuildCtx) -> BuildResult:
            target_dir = _resolve(ctx, dest_rel)
            with tempfile.TemporaryDirectory(
                prefix="openwrt-build-archive-"
            ) as temporary:
                archive_path = os.path.join(temporary, archive_name)
                result = download_file(url, archive_path, sha256=sha256)
                if result.result != BUILD_SUCCESS:
                    return result

                extracted = os.path.join(temporary, "extracted")
                result = extract_archive(archive_path, extracted, kind=kind)
                if result.result != BUILD_SUCCESS:
                    return result

                try:
                    os.makedirs(target_dir, exist_ok=True)
                    copy_tree_overlay(extracted, target_dir)
                except OSError as exc:
                    return BuildResult.fatal(
                        f"cannot merge {archive_name} into {target_dir}: {exc}"
                    )
            return BuildResult.success()

        self._add(f"download and extract {url} -> {dest_rel}", do_fetch)
        if self._dest is None:
            self._dest = dest_rel
        return self

    def copyFiles(self, source: str, dest: str = "") -> "PackageSourceCode":
        """Copy a local file or directory tree into the build tree."""
        if not source:
            raise ValueError("source must not be empty")
        source_abs = os.path.abspath(source)
        dest_rel = _relative_dest(dest)

        def do_copy(ctx: BuildCtx) -> BuildResult:
            target = _resolve(ctx, dest_rel)
            operation = f"copy {source_abs} into {target}"

            if not os.path.exists(source_abs):
                return BuildResult.fatal(f"{operation} failed: source does not exist")

            try:
                if os.path.isdir(source_abs):
                    if os.path.lexists(target) and not os.path.isdir(target):
                        remove_path(target)
                    os.makedirs(target, exist_ok=True)
                    copy_tree_overlay(source_abs, target)
                else:
                    if os.path.isdir(target):
                        target = os.path.join(target, os.path.basename(source_abs))
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    shutil.copy2(source_abs, target)
            except OSError as exc:
                return BuildResult.fatal(f"{operation} failed: {exc}")

            return BuildResult.success()

        self._add(f"copy {source_abs} -> {dest_rel}", do_copy)
        return self

    def applyPatches(self, patch: str, dest: str = "") -> "PackageSourceCode":
        """Apply one patch file or a directory of patches to dest."""
        if not patch:
            raise ValueError("patch must not be empty")
        patch_abs = os.path.abspath(patch)
        dest_rel = _relative_dest(dest)

        def do_apply(ctx: BuildCtx) -> BuildResult:
            target = _resolve(ctx, dest_rel)
            operation = f"apply {patch_abs} in {target}"

            if not os.path.exists(patch_abs):
                return BuildResult.fatal(f"{operation} failed: patch does not exist")
            if not os.path.isdir(target):
                return BuildResult.fatal(
                    f"{operation} failed: destination is not a directory"
                )

            patch_files = list_patch_files(patch_abs)
            if not patch_files:
                return BuildResult.fatal(f"{operation} failed: no patch files found")

            for patch_file in patch_files:
                name = os.path.basename(patch_file)
                if is_applied(patch_file, target):
                    continue
                error = apply_patch_file(patch_file, target)
                if error is not None:
                    return BuildResult.fatal(
                        f"{operation} failed on {name}: {error}"
                    )
            return BuildResult.success()

        self._add(f"apply patches {patch_abs} -> {dest_rel}", do_apply)
        return self


class Package:
    """A named source package."""

    def __init__(
        self,
        name: str,
        src: Optional[PackageSourceCode] = None,
        *,
        depends: tuple[str, ...] = (),
    ) -> None:
        if not name or not isinstance(name, str):
            raise ValueError("package name must not be empty")
        if src is not None and not isinstance(src, PackageSourceCode):
            raise TypeError("src must be a PackageSourceCode")
        self.name = name
        self.src = src
        self.depends = tuple(depends)

    def getActions(self) -> list[Step]:
        if self.src is None:
            return []
        return self.src.getActions()
