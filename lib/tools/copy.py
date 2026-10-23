"""Copy files and directory trees into the build tree."""

from __future__ import annotations

import os
import shutil


def remove_path(path: str) -> None:
    """Remove a file, a symlink or a whole directory tree."""
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.unlink(path)


def copy_tree_overlay(source: str, dest: str) -> None:
    """Copy the contents of source on top of the existing directory dest.

    Unlike shutil.copytree(..., dirs_exist_ok=True), conflicting symlinks and
    entries whose type changed are replaced, so the copy can be re-applied
    (retry) or landed on top of an older version of the tree.
    """
    with os.scandir(source) as entries:
        for entry in entries:
            target = os.path.join(dest, entry.name)

            if entry.is_symlink():
                if os.path.lexists(target):
                    remove_path(target)
                os.symlink(os.readlink(entry.path), target)
            elif entry.is_dir(follow_symlinks=False):
                if os.path.lexists(target) and not os.path.isdir(target):
                    remove_path(target)
                os.makedirs(target, exist_ok=True)
                copy_tree_overlay(entry.path, target)
            else:
                if os.path.islink(target) or os.path.isdir(target):
                    remove_path(target)
                shutil.copy2(entry.path, target)
