"""Git helpers: run git, fetch a repository into a build directory."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from typing import Optional

from lib.build import BuildResult
from lib.tools.run import (
    RETURNCODE_MISSING,
    error_detail,
    failure_reason,
    run,
)

log = logging.getLogger("openwrt-build")

# git errors which mean "this ref does not exist", not "the network failed".
_MISSING_REF_MARKERS = (
    "couldn't find remote ref",
    "could not find remote ref",
    "not our ref",
    "unadvertised object",
    "unknown revision",
    "bad object",
    "no such remote ref",
    "remote branch",
    "reference is not a tree",
)


def run_git(*args: str) -> subprocess.CompletedProcess[str]:
    """Run git without a shell, capturing output instead of raising."""
    return run(["git", *args])


def git_error_detail(proc: subprocess.CompletedProcess[str]) -> str:
    """Turn a failed git invocation into one short, reportable line."""
    return failure_reason(proc, program="git", max_output=300)


def _normalize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if url.endswith(".git"):
        url = url[:-4]
    return url


def _is_git_repo(path: str) -> bool:
    if not os.path.isdir(path):
        return False
    proc = run_git("-C", path, "rev-parse", "--is-inside-work-tree")
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def _classify(proc: subprocess.CompletedProcess[str], operation: str) -> BuildResult:
    detail = error_detail(proc, operation, program="git", max_output=300)
    if proc.returncode == RETURNCODE_MISSING:
        return BuildResult.fatal(detail)
    lowered = (proc.stderr or "").lower()
    if any(marker in lowered for marker in _MISSING_REF_MARKERS):
        return BuildResult.unrecoverable(detail)
    return BuildResult.recoverable(detail)


def _fetch_into(repo: str, ref: str) -> subprocess.CompletedProcess[str]:
    """Fetch ``ref`` (or the default HEAD) into an existing repository."""
    if ref:
        proc = run_git("-C", repo, "fetch", "--depth", "1", "origin", ref)
        if proc.returncode != 0:
            # Some servers refuse fetching an unadvertised SHA with --depth.
            proc = run_git("-C", repo, "fetch", "origin", ref)
        return proc
    proc = run_git("-C", repo, "fetch", "--depth", "1", "origin", "HEAD")
    if proc.returncode != 0:
        proc = run_git("-C", repo, "fetch", "origin")
    return proc


def _checkout_fetched(repo: str) -> subprocess.CompletedProcess[str]:
    return run_git("-C", repo, "checkout", "-f", "--detach", "FETCH_HEAD")


def _is_full_sha(ref: str) -> bool:
    return len(ref) == 40 and all(c in "0123456789abcdefABCDEF" for c in ref)


def _is_empty_dir(path: str) -> bool:
    if not os.path.isdir(path) or os.path.islink(path):
        return False
    try:
        return not os.listdir(path)
    except OSError:
        return False


def _remove_destination(path: str) -> Optional[str]:
    """Delete a stale destination, returning an error message on failure."""
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.remove(path)
    except OSError as exc:
        return f"cannot remove {path}: {exc}"
    return None


def _clone_atomic(url: str, dest: str, ref: str) -> BuildResult:
    partial = dest + ".partial"
    if os.path.lexists(partial):
        shutil.rmtree(partial, ignore_errors=True)

    if ref:
        init = run_git("init", "-q", partial)
        if init.returncode != 0:
            shutil.rmtree(partial, ignore_errors=True)
            return _classify(init, f"git init {partial}")

        remote = run_git("-C", partial, "remote", "add", "origin", url)
        if remote.returncode != 0:
            shutil.rmtree(partial, ignore_errors=True)
            return _classify(remote, f"git remote add origin {url}")

        fetched = _fetch_into(partial, ref)
        if fetched.returncode != 0:
            shutil.rmtree(partial, ignore_errors=True)
            return _classify(fetched, f"git fetch {url} @ {ref}")

        checked_out = _checkout_fetched(partial)
        if checked_out.returncode != 0:
            shutil.rmtree(partial, ignore_errors=True)
            return BuildResult.unrecoverable(
                error_detail(
                    checked_out,
                    f"checkout {ref!r} in {dest}",
                    program="git",
                    max_output=300,
                )
            )
    else:
        cloned = run_git("clone", "--depth", "1", url, partial)
        if cloned.returncode != 0:
            shutil.rmtree(partial, ignore_errors=True)
            return _classify(cloned, f"git clone {url} into {dest}")

    try:
        os.replace(partial, dest)
    except OSError as exc:
        shutil.rmtree(partial, ignore_errors=True)
        return BuildResult.fatal(f"cannot move {partial} to {dest}: {exc}")
    return BuildResult.success()


def fetch_repo(url: str, dest: str, ref: str = "") -> BuildResult:
    """Make ``dest`` a checkout of ``url`` at ``ref``.

    The destination is created atomically (``dest.partial`` then rename) so a
    failed retry never reuses a half-written clone.  An existing checkout is
    fetched and force-checked out; its origin must match ``url``.  A
    destination that is not a git repository, or that tracks another origin,
    is removed with a warning and cloned again.
    """
    if not url:
        return BuildResult.fatal("git repository url must not be empty")
    if not dest:
        return BuildResult.fatal("git destination must not be empty")

    dest = os.path.abspath(dest)

    if os.path.lexists(dest):
        if _is_git_repo(dest):
            origin = run_git("-C", dest, "remote", "get-url", "origin")
            if origin.returncode != 0:
                return BuildResult.fatal(
                    f"{dest} has no usable origin: {git_error_detail(origin)}"
                )
            if _normalize_url(origin.stdout.strip()) == _normalize_url(url):
                if ref and _is_full_sha(ref):
                    head = head_commit(dest)
                    if head is not None and head.lower() == ref.lower():
                        return BuildResult.success()

                fetched = _fetch_into(dest, ref)
                if fetched.returncode != 0:
                    return _classify(
                        fetched, f"git fetch {url} @ {ref or 'HEAD'}"
                    )

                checked_out = _checkout_fetched(dest)
                if checked_out.returncode != 0:
                    return BuildResult.unrecoverable(
                        f"checkout {ref or 'FETCH_HEAD'!r} in {dest} failed: "
                        f"{git_error_detail(checked_out)}"
                    )
                return BuildResult.success()

            log.warning(
                "%s tracks %r, not %r; removing it to change the source",
                dest,
                origin.stdout.strip(),
                url,
            )
        else:
            if not _is_empty_dir(dest):
                log.warning(
                    "%s exists but is not a git repository; "
                    "removing it to let the build recreate it",
                    dest,
                )

        failure = _remove_destination(dest)
        if failure:
            return BuildResult.fatal(failure)

    return _clone_atomic(url, dest, ref)


def is_tracked(repo_root: str, relative_path: str) -> bool:
    """Return True when ``relative_path`` is tracked by the repository."""
    proc = run_git("-C", repo_root, "ls-files", "--error-unmatch", relative_path)
    return proc.returncode == 0


def head_commit(repo_dir: str) -> Optional[str]:
    """Return the current commit of ``repo_dir``, or None."""
    proc = run_git("-C", repo_dir, "rev-parse", "HEAD")
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    return value or None


def current_branch(repo_dir: str) -> Optional[str]:
    """Return the checked-out branch of ``repo_dir``, or None."""
    proc = run_git("-C", repo_dir, "rev-parse", "--abbrev-ref", "HEAD")
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    if not value or value == "HEAD":
        return None
    return value


def switch_branch(repo_dir: str, branch: str) -> BuildResult:
    """Check out ``branch`` in a feed repository and track its remote.

    The remote branch is fetched first, then checked out.  A missing local
    branch is created with ``origin/<branch>`` as its upstream; an existing
    local branch is preserved.  The explicit upstream update is required
    because ``scripts/feeds update`` runs ``git pull --ff-only`` without
    branch arguments.
    """
    if (
        not branch
        or branch.startswith("-")
        or any(ch.isspace() for ch in branch)
        or any(ch in branch for ch in ";^:*?[\\~\0")
        or ".." in branch
    ):
        return BuildResult.fatal(f"invalid branch {branch!r}")
    if not _is_git_repo(repo_dir):
        return BuildResult.fatal(f"{repo_dir} is not a git repository")

    fetched = run_git(
        "-C",
        repo_dir,
        "fetch",
        "--depth",
        "1",
        "origin",
        f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
    )
    if fetched.returncode != 0:
        return _classify(fetched, f"git fetch {branch!r} in {repo_dir}")

    local = run_git(
        "-C", repo_dir, "rev-parse", "--verify", f"refs/heads/{branch}"
    )
    if local.returncode == 0:
        checked = run_git("-C", repo_dir, "checkout", branch)
    else:
        checked = run_git(
            "-C", repo_dir, "checkout", "-b", branch, f"origin/{branch}"
        )
    if checked.returncode != 0:
        return BuildResult.fatal(
            f"cannot switch {repo_dir} to branch {branch!r}: "
            f"{git_error_detail(checked)}"
        )

    for key, value in (
        (f"branch.{branch}.remote", "origin"),
        (f"branch.{branch}.merge", f"refs/heads/{branch}"),
    ):
        upstream = run_git(
            "-C", repo_dir, "config", "--local", key, value
        )
        if upstream.returncode != 0:
            return BuildResult.fatal(
                f"cannot set upstream for branch {branch!r} in "
                f"{repo_dir}: {git_error_detail(upstream)}"
            )
    return BuildResult.success()
