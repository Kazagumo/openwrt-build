"""Small helpers shared by tests (no network access)."""

from __future__ import annotations

import os
import subprocess


def git(cwd: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", cwd, *args],
        capture_output=True,
        text=True,
        check=False,
    )


def git_ok(cwd: str, *args: str) -> str:
    proc = git(cwd, *args)
    if proc.returncode != 0:
        raise AssertionError(f"git {args} failed: {proc.stderr}")
    return proc.stdout.strip()


def make_repo(path: str) -> dict[str, str]:
    """Create a repository with two commits and one tag; return revisions."""
    os.makedirs(path, exist_ok=True)
    git_ok(path, "init", "-q")
    git_ok(path, "config", "user.name", "Test")
    git_ok(path, "config", "user.email", "test@example.com")

    with open(os.path.join(path, "file.txt"), "w", encoding="utf-8") as handle:
        handle.write("one\n")
    git_ok(path, "add", "file.txt")
    git_ok(path, "commit", "-qm", "first")
    first = git_ok(path, "rev-parse", "HEAD")
    git_ok(path, "tag", "v1")

    with open(os.path.join(path, "file.txt"), "w", encoding="utf-8") as handle:
        handle.write("two\n")
    git_ok(path, "add", "file.txt")
    git_ok(path, "commit", "-qm", "second")
    second = git_ok(path, "rev-parse", "HEAD")

    return {"first": first, "second": second, "tag": "v1"}


def write_packageinfo(path: str, blocks: list[tuple[str, list[str]]]) -> None:
    """Write a minimal .packageinfo: [(source_makefile, [package, ...])]."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        for source, packages in blocks:
            handle.write(f"Source-Makefile: {source}\n")
            for package in packages:
                handle.write(f"\nPackage: {package}\nVersion: 1\n")
            handle.write("\n@@\n\n")
