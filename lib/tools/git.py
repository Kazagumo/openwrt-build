"""Git helpers: run git, fetch a repository into a build directory."""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import Optional

from lib.build import BuildResult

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
    try:
        return subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return subprocess.CompletedProcess(
            args=["git", *args],
            returncode=127,
            stdout="",
            stderr=str(exc),
        )


def git_error_detail(proc: subprocess.CompletedProcess[str]) -> str:
    """Turn a failed git invocation into one short, reportable line."""
    output = (proc.stderr or "").strip() or (proc.stdout or "").strip()
    output = " ".join(output.split())
    if len(output) > 300:
        output = output[:297] + "..."
    if proc.returncode == 127:
        return f"git is not available ({output})" if output else "git is not available"
    if not output:
        return f"git exited with status {proc.returncode}"
    return f"exit status {proc.returncode}: {output}"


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
    detail = f"{operation} failed: {git_error_detail(proc)}"
    if proc.returncode == 127:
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
                f"checkout {ref!r} in {dest} failed: {git_error_detail(checked_out)}"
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
    fetched and force-checked out; its origin must match ``url``.
    """
    if not url:
        return BuildResult.fatal("git repository url must not be empty")
    if not dest:
        return BuildResult.fatal("git destination must not be empty")

    dest = os.path.abspath(dest)

    if os.path.lexists(dest):
        if os.path.isdir(dest) and not _is_git_repo(dest):
            try:
                if not os.listdir(dest):
                    os.rmdir(dest)
                else:
                    return BuildResult.fatal(
                        f"{dest} exists but is not a git repository; "
                        "remove it to let the build recreate it"
                    )
            except OSError as exc:
                return BuildResult.fatal(f"cannot inspect {dest}: {exc}")

        if os.path.lexists(dest):
            origin = run_git("-C", dest, "remote", "get-url", "origin")
            if origin.returncode != 0:
                return BuildResult.fatal(
                    f"{dest} has no usable origin: {git_error_detail(origin)}"
                )
            if _normalize_url(origin.stdout.strip()) != _normalize_url(url):
                return BuildResult.fatal(
                    f"{dest} tracks {origin.stdout.strip()!r}, "
                    f"not {url!r}; remove it to change the source"
                )

            if ref and _is_full_sha(ref):
                head = head_commit(dest)
                if head is not None and head.lower() == ref.lower():
                    return BuildResult.success()

            fetched = _fetch_into(dest, ref)
            if fetched.returncode != 0:
                return _classify(fetched, f"git fetch {url} @ {ref or 'HEAD'}")

            checked_out = _checkout_fetched(dest)
            if checked_out.returncode != 0:
                return BuildResult.unrecoverable(
                    f"checkout {ref or 'FETCH_HEAD'!r} in {dest} failed: "
                    f"{git_error_detail(checked_out)}"
                )
            return BuildResult.success()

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
