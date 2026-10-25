"""Run external programs and turn their failures into consistent messages.

This is the only module in :mod:`lib.tools` that talks to
:mod:`subprocess`.  Git, make and download helpers build on it so a missing
executable or a timeout looks the same everywhere.
"""

from __future__ import annotations

import shutil
import subprocess
from typing import Optional, Sequence

# Synthetic return codes, mirroring shell conventions.
RETURNCODE_MISSING = 127
RETURNCODE_TIMEOUT = 124

DEFAULT_MAX_OUTPUT = 800


def run(
    args: Sequence[str],
    *,
    cwd: Optional[str] = None,
    timeout: Optional[int] = None,
    env: Optional[dict[str, str]] = None,
    operation: str = "",
    forward_stdout: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run ``args`` without a shell, capturing output instead of raising.

    A missing executable is reported as return code 127 and a timeout as 124,
    so callers only have to inspect ``returncode``.  ``operation`` names the
    command in timeout messages and defaults to the command line.

    With ``forward_stdout=True`` the child inherits the terminal's stdout
    instead of having it captured; stderr is still captured for failure
    reporting.
    """
    command = list(args)
    output_options: dict[str, object]
    if forward_stdout:
        output_options = {"stdout": None, "stderr": subprocess.PIPE}
    else:
        output_options = {"capture_output": True}
    try:
        return subprocess.run(
            command,
            cwd=cwd,
            text=True,
            check=False,
            timeout=timeout,
            env=env,
            **output_options,
        )
    except OSError as exc:
        return subprocess.CompletedProcess(
            command, RETURNCODE_MISSING, "", str(exc)
        )
    except subprocess.TimeoutExpired:
        label = operation or " ".join(command)
        return subprocess.CompletedProcess(
            command,
            RETURNCODE_TIMEOUT,
            "",
            f"{label} timed out after {timeout}s",
        )


def missing_result(
    args: Sequence[str], message: str
) -> subprocess.CompletedProcess[str]:
    """Return a synthetic 127 result for an executable that was not found."""
    return subprocess.CompletedProcess(
        list(args), RETURNCODE_MISSING, "", message
    )


def find_program(*names: str) -> Optional[tuple[str, str]]:
    """Return ``(name, path)`` for the first *names* entry found on PATH."""
    for name in names:
        path = shutil.which(name)
        if path is not None:
            return name, path
    return None


def failure_reason(
    proc: subprocess.CompletedProcess[str],
    *,
    program: str = "",
    max_output: int = DEFAULT_MAX_OUTPUT,
) -> str:
    """Describe why ``proc`` failed in one short line.

    Output is taken from stderr, falling back to stdout, collapsed to a single
    line and truncated to roughly ``max_output`` characters.  When ``program``
    is given it is named in the reason (``"git is not available"``).
    """
    output = (proc.stderr or "").strip() or (proc.stdout or "").strip()
    output = " ".join(output.split())
    if len(output) > max_output:
        output = "..." + output[-(max_output - 3):]

    if proc.returncode == RETURNCODE_MISSING:
        reason = (
            f"{program} is not available"
            if program
            else "executable not available"
        )
        return f"{reason} ({output})" if output else reason
    if not output:
        if program:
            return f"{program} exited with status {proc.returncode}"
        return f"exit status {proc.returncode}"
    return f"exit status {proc.returncode}: {output}"


def error_detail(
    proc: subprocess.CompletedProcess[str],
    operation: str,
    *,
    program: str = "",
    max_output: int = DEFAULT_MAX_OUTPUT,
) -> str:
    """Return ``<operation> failed: <failure_reason>``."""
    reason = failure_reason(proc, program=program, max_output=max_output)
    return f"{operation} failed: {reason}"
