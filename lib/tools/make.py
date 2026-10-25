"""Locate and run GNU make for the OpenWrt build.

OpenWrt requires GNU make >= 4.  macOS ships an old ``/usr/bin/make``, so
``gmake`` is preferred when it is installed.  The generic process runner lives
in :mod:`lib.tools.run`; this module only adds make discovery, the
``make -s`` command line and the GNU make PATH shim.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from typing import Iterator, Optional

from lib.tools.run import find_program, missing_result, run

MAKE_TIMEOUT = 1800


def find_make() -> Optional[str]:
    """Return ``gmake`` when installed (macOS), otherwise ``make``."""
    found = find_program("gmake", "make")
    return found[1] if found is not None else None


def run_make(
    cwd: str,
    *args: str,
    timeout: Optional[int] = MAKE_TIMEOUT,
    env: Optional[dict[str, str]] = None,
    silent: bool = True,
    forward_stdout: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run ``make`` in ``cwd``, preferring GNU make.

    ``silent`` keeps the historical ``make -s`` invocation; full build steps
    pass ``silent=False`` so make's normal command trace is not suppressed.
    ``forward_stdout`` lets the child write to the terminal while stderr is
    still captured for failure reporting.

    A missing make binary is reported as exit status 127, just like an
    ``OSError`` from :func:`lib.tools.run.run`, so callers have one failure
    path.
    """
    command = ["make"]
    if silent:
        command.append("-s")
    command.extend(args)
    make = find_make()
    if make is None:
        return missing_result(command, "GNU make is not available")
    command[0] = make
    operation = ("make -s " if silent else "make ") + " ".join(args)
    return run(
        command,
        cwd=cwd,
        timeout=timeout,
        operation=operation,
        env=env,
        forward_stdout=forward_stdout,
    )


@contextmanager
def gnu_make_env() -> Iterator[Optional[dict[str, str]]]:
    """Yield an environment whose ``PATH`` maps ``make`` to GNU make.

    OpenWrt's ``scripts/diffconfig.sh`` invokes plain ``make`` internally, so
    macOS needs a temporary shim directory.  ``None`` means GNU make is not
    available (or the shim could not be created).
    """
    make = find_make()
    if make is None:
        yield None
        return

    make = os.path.abspath(make)
    with tempfile.TemporaryDirectory(prefix="openwrt-build-make-") as shim:
        link = os.path.join(shim, "make")
        try:
            os.symlink(make, link)
        except OSError:
            try:
                shutil.copy2(make, link)
                os.chmod(link, 0o755)
            except OSError:
                yield None
                return

        env = os.environ.copy()
        env["PATH"] = shim + os.pathsep + env.get("PATH", "")
        yield env
