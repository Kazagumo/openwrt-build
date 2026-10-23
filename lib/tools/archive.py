"""Extract zip and tar archives with path and link safety checks."""

from __future__ import annotations

import lzma
import ntpath
import os
import shutil
import stat
import tarfile
import zipfile
from typing import Optional

from lib.build import BuildResult
from lib.tools.copy import remove_path

# Longest suffixes first: .tar.gz must win over .tar.
_SUFFIXES = (
    (".tar.gz", "tar.gz"),
    (".tar.xz", "tar.xz"),
    (".tgz", "tar.gz"),
    (".txz", "tar.xz"),
    (".zip", "zip"),
    (".tar", "tar"),
)

_TAR_MODES = {
    "tar": "r:",
    "tar.gz": "r:gz",
    "tar.xz": "r:xz",
}


def archive_kind(filename: str) -> str:
    """Return ``zip``, ``tar``, ``tar.gz`` or ``tar.xz`` for *filename*.

    ``.tgz`` and ``.txz`` are accepted as aliases for the compressed tar
    formats.  Anything else raises ``ValueError`` at declaration time.
    """
    lower = os.path.basename(filename).lower()
    for suffix, kind in _SUFFIXES:
        if lower.endswith(suffix):
            return kind
    raise ValueError(
        f"unsupported archive {filename!r}; "
        "expected .zip, .tar, .tar.gz or .tar.xz"
    )


def _member_parts(root: str, name: str) -> tuple[str, tuple[str, ...]]:
    """Return the absolute target path and components for an archive name.

    Absolute paths, drive-qualified paths and any ``..`` component are
    rejected instead of being normalized away, so a malicious archive cannot
    escape the destination directory.
    """
    if not name or "\0" in name:
        raise ValueError(f"unsafe archive member {name!r}")

    normalized = name.replace("\\", "/")
    if (
        normalized.startswith("/")
        or ntpath.isabs(normalized)
        or ntpath.splitdrive(normalized)[0]
    ):
        raise ValueError(f"unsafe archive member {name!r}: absolute path")

    parts = tuple(
        part for part in normalized.split("/") if part not in ("", ".")
    )
    if any(part == ".." for part in parts):
        raise ValueError(f"unsafe archive member {name!r}: '..' component")

    root_abs = os.path.abspath(root)
    target = os.path.abspath(os.path.join(root_abs, *parts))
    try:
        common = os.path.commonpath([root_abs, target])
    except ValueError:
        common = ""
    if common != root_abs:
        raise ValueError(f"unsafe archive member {name!r}: escapes destination")
    return target, parts


def _link_target(
    root: str,
    link_path: str,
    target: str,
    *,
    relative_to_link_dir: bool,
) -> None:
    """Validate a symlink or hardlink target and keep it inside *root*."""
    if not target or "\0" in target:
        raise ValueError(f"unsafe link target {target!r} for {link_path!r}")

    normalized = target.replace("\\", "/")
    if (
        normalized.startswith("/")
        or ntpath.isabs(normalized)
        or ntpath.splitdrive(normalized)[0]
    ):
        raise ValueError(
            f"unsafe link target {target!r} for {link_path!r}: absolute path"
        )

    root_abs = os.path.abspath(root)
    base = os.path.dirname(link_path) if relative_to_link_dir else root_abs
    resolved = os.path.abspath(os.path.join(base, normalized))
    try:
        common = os.path.commonpath([root_abs, resolved])
    except ValueError:
        common = ""
    if common != root_abs:
        raise ValueError(
            f"unsafe link target {target!r} for {link_path!r}: escapes destination"
        )


def _remove_existing(path: str) -> None:
    if os.path.lexists(path):
        remove_path(path)


def _ensure_parent(path: str) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)


def _chmod(path: str, mode: int) -> None:
    permissions = mode & 0o777
    if permissions:
        os.chmod(path, permissions)


def _extract_zip(archive: str, dest: str) -> None:
    root = os.path.abspath(dest)
    directory_modes: list[tuple[str, int]] = []

    with zipfile.ZipFile(archive) as bundle:
        for info in bundle.infolist():
            target, parts = _member_parts(root, info.filename)
            raw_mode = info.external_attr >> 16
            file_type = stat.S_IFMT(raw_mode)

            if file_type == stat.S_IFLNK:
                if not parts:
                    raise ValueError(
                        f"unsafe archive member {info.filename!r}"
                    )
                _ensure_parent(target)
                with bundle.open(info) as handle:
                    link = handle.read().decode(
                        "utf-8", errors="surrogateescape"
                    )
                _link_target(root, target, link, relative_to_link_dir=True)
                _remove_existing(target)
                os.symlink(link, target)
                continue

            if info.is_dir() or file_type == stat.S_IFDIR:
                if not parts:
                    continue
                os.makedirs(target, exist_ok=True)
                directory_modes.append((target, raw_mode))
                continue

            if not parts:
                raise ValueError(f"unsafe archive member {info.filename!r}")
            if file_type not in (0, stat.S_IFREG):
                raise ValueError(
                    f"unsupported zip member {info.filename!r}: "
                    "not a regular file or directory"
                )

            _ensure_parent(target)
            _remove_existing(target)
            with bundle.open(info) as source, open(target, "wb") as output:
                shutil.copyfileobj(source, output)
            _chmod(target, raw_mode)

    for path, mode in reversed(directory_modes):
        _chmod(path, mode)


def _extract_tar(archive: str, dest: str, kind: str) -> None:
    root = os.path.abspath(dest)
    directory_modes: list[tuple[str, int]] = []

    with tarfile.open(archive, _TAR_MODES[kind]) as bundle:
        for member in bundle:
            target, parts = _member_parts(root, member.name)

            if member.isdir():
                if not parts:
                    continue
                os.makedirs(target, exist_ok=True)
                directory_modes.append((target, member.mode))
                continue

            if not parts:
                raise ValueError(f"unsafe archive member {member.name!r}")

            if member.issym():
                _ensure_parent(target)
                _link_target(
                    root, target, member.linkname, relative_to_link_dir=True
                )
                _remove_existing(target)
                os.symlink(member.linkname, target)
                continue

            if member.islnk():
                source_path, source_parts = _member_parts(
                    root, member.linkname
                )
                if not source_parts:
                    raise ValueError(
                        f"unsafe hardlink target {member.linkname!r} "
                        f"for {member.name!r}"
                    )
                _ensure_parent(target)
                if not os.path.exists(source_path):
                    raise ValueError(
                        f"hardlink target {member.linkname!r} does not exist "
                        f"for {member.name!r}"
                    )
                _remove_existing(target)
                os.link(source_path, target)
                continue

            if member.isfile():
                source = bundle.extractfile(member)
                if source is None:
                    raise ValueError(
                        f"cannot read tar member {member.name!r}"
                    )
                _ensure_parent(target)
                _remove_existing(target)
                with source, open(target, "wb") as output:
                    shutil.copyfileobj(source, output)
                _chmod(target, member.mode)
                continue

            raise ValueError(
                f"unsupported tar member {member.name!r}: "
                "not a regular file, directory or link"
            )

    for path, mode in reversed(directory_modes):
        _chmod(path, mode)


def extract_archive(
    archive: str,
    dest: str,
    *,
    kind: Optional[str] = None,
) -> BuildResult:
    """Extract *archive* into *dest*, merging with any existing contents.

    Paths and link targets are validated to stay inside *dest*; special files
    (devices, fifos) are rejected.  The archive file itself is left in place;
    callers that download into a temporary directory remove it themselves.
    """
    if kind is None:
        try:
            kind = archive_kind(archive)
        except ValueError as exc:
            return BuildResult.fatal(str(exc))
    if kind not in _TAR_MODES and kind != "zip":
        return BuildResult.fatal(f"unsupported archive kind {kind!r}")

    try:
        os.makedirs(dest, exist_ok=True)
        if kind == "zip":
            _extract_zip(archive, dest)
        else:
            _extract_tar(archive, dest, kind)
    except (
        OSError,
        ValueError,
        EOFError,
        KeyError,
        RuntimeError,
        tarfile.TarError,
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        lzma.LZMAError,
    ) as exc:
        return BuildResult.fatal(
            f"extract {os.path.basename(archive)} failed: {exc}"
        )
    return BuildResult.success()
