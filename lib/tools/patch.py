"""Apply patch files to a directory in the build tree."""

from __future__ import annotations

import os
from typing import Optional

from lib.tools.git import git_error_detail, run_git


def list_patch_files(patch: str) -> list[str]:
    """Return the patch files to apply, in application order.

    patch may be a single file or a directory. For a directory, the regular
    files at its top level are returned sorted alphabetically (case
    insensitive); hidden files, subdirectories and *.orig / *.rej backups are
    skipped.
    """
    if not os.path.isdir(patch):
        return [patch]

    names = [
        name
        for name in os.listdir(patch)
        if not name.startswith(".")
        and not name.endswith((".orig", ".rej"))
        and os.path.isfile(os.path.join(patch, name))
    ]
    names.sort(key=str.casefold)
    return [os.path.join(patch, name) for name in names]


def apply_patch_file(patch_file: str, dest: str) -> Optional[str]:
    """Apply one patch file to dest; return None or a short error."""
    # dest is passed via -C, so a relative patch path would be resolved
    # against dest; always hand git an absolute path.
    proc = run_git(
        "-C",
        dest,
        "apply",
        "--whitespace=nowarn",
        os.path.abspath(patch_file),
    )
    if proc.returncode == 0:
        return None
    return git_error_detail(proc)


def is_applied(patch_file: str, dest: str) -> bool:
    """Return True when the patch is already present in dest."""
    forward = run_git(
        "-C", dest, "apply", "--check", "--whitespace=nowarn",
        os.path.abspath(patch_file),
    )
    if forward.returncode == 0:
        return False
    reverse = run_git(
        "-C", dest, "apply", "--reverse", "--check", "--whitespace=nowarn",
        os.path.abspath(patch_file),
    )
    return reverse.returncode == 0
