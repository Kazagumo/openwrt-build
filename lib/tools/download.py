"""Download files with the first available tool: aria2c, wget or curl."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import urllib.parse
from typing import Optional

from lib.build import BuildResult

# Preference order: most capable/fastest first, curl as the last resort.
DOWNLOADERS = ("aria2c", "wget", "curl")


def filename_from_url(url: str) -> str:
    """Return the last path component of url, used as the local file name."""
    path = urllib.parse.urlsplit(url).path
    name = urllib.parse.unquote(path.rsplit("/", 1)[-1])
    if not name or name in (os.curdir, os.pardir):
        raise ValueError(f"cannot derive a file name from url {url!r}")
    return name


def _validate_url(url: str) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"only http(s) urls are supported, got {url!r}")


class Downloader:
    """A command line downloader found on PATH."""

    def __init__(self, name: str, path: str) -> None:
        self.name = name
        self.path = path

    def _command(self, url: str, dest: str) -> list[str]:
        if self.name == "aria2c":
            return [
                self.path,
                "--allow-overwrite=true",
                "--auto-file-renaming=false",
                "--max-tries=1",
                "--console-log-level=warn",
                "--summary-interval=0",
                "--dir", os.path.dirname(dest) or os.curdir,
                "--out", os.path.basename(dest),
                url,
            ]
        if self.name == "wget":
            return [
                self.path,
                "--tries=1",
                "--timeout=30",
                "--output-document", dest,
                url,
            ]
        return [
            self.path,
            "--fail",
            "--location",
            "--silent",
            "--show-error",
            "--retry", "1",
            "--connect-timeout", "30",
            "--output", dest,
            url,
        ]

    def download(self, url: str, dest: str) -> subprocess.CompletedProcess[str]:
        command = self._command(url, dest)
        try:
            return subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            return subprocess.CompletedProcess(
                args=command,
                returncode=127,
                stdout="",
                stderr=str(exc),
            )


def find_downloader() -> Optional[Downloader]:
    """Return the first downloader available on PATH, in preference order."""
    for name in DOWNLOADERS:
        path = shutil.which(name)
        if path is not None:
            return Downloader(name, path)
    return None


def download_error_detail(proc: subprocess.CompletedProcess[str]) -> str:
    """Turn a failed download into one short, reportable line."""
    output = (proc.stderr or "").strip() or (proc.stdout or "").strip()
    output = " ".join(output.split())
    if len(output) > 300:
        output = output[:297] + "..."
    if proc.returncode == 127 and not output:
        return "no downloader available"
    if not output:
        return f"downloader exited with status {proc.returncode}"
    return f"exit status {proc.returncode}: {output}"


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_file(url: str, dest: str, *, sha256: str = "") -> BuildResult:
    """Download ``url`` to ``dest`` atomically, optionally checking sha256."""
    try:
        _validate_url(url)
    except ValueError as exc:
        return BuildResult.fatal(str(exc))
    if not dest:
        return BuildResult.fatal("download destination must not be empty")

    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    partial = dest + ".partial"
    if os.path.lexists(partial):
        try:
            os.unlink(partial)
        except OSError as exc:
            return BuildResult.fatal(f"cannot remove {partial}: {exc}")

    downloader = find_downloader()
    if downloader is None:
        return BuildResult.fatal(
            f"no downloader available (tried {', '.join(DOWNLOADERS)})"
        )

    proc = downloader.download(url, partial)
    if proc.returncode != 0:
        try:
            os.unlink(partial)
        except OSError:
            pass
        detail = f"download {url} to {dest} failed: {download_error_detail(proc)}"
        if proc.returncode == 127:
            return BuildResult.fatal(detail)
        return BuildResult.recoverable(detail)

    if sha256:
        actual = _sha256(partial)
        if actual.lower() != sha256.lower():
            try:
                os.unlink(partial)
            except OSError:
                pass
            return BuildResult.recoverable(
                f"sha256 mismatch for {url}: expected {sha256}, got {actual}"
            )

    try:
        os.replace(partial, dest)
    except OSError as exc:
        return BuildResult.fatal(f"cannot move {partial} to {dest}: {exc}")
    return BuildResult.success()
