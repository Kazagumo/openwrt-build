"""Generate, validate and diff the OpenWrt ``.config`` file."""

from __future__ import annotations

import errno
import logging
import os
import re
import shutil
from typing import Optional

from lib.build import BuildResult
from lib.tools import make as make_tools
from lib.tools import run as run_tools

log = logging.getLogger("openwrt-build")

SEED_DIR = "config"
DEFCONFIG_NAME = "defconfig"
CONFIG_NAME = ".config"
DIFF_NAME = "config.diff"
DIFF_TIMEOUT = 1800


def profile_slug(profile: str) -> str:
    """Turn a human profile name into an OpenWrt device symbol suffix."""
    return re.sub(r"[^a-z0-9]+", "_", profile.strip().lower()).strip("_")


def _write_atomic(path: str, content: str) -> BuildResult:
    absolute = os.path.abspath(path)
    try:
        os.makedirs(os.path.dirname(absolute), exist_ok=True)
        temporary = absolute + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(temporary, absolute)
    except OSError as exc:
        try:
            os.unlink(absolute + ".tmp")
        except OSError:
            pass
        return BuildResult.fatal(f"cannot write {absolute}: {exc}")
    return BuildResult.success()


def prepare_seed_config(staging: str, openwrt_root: str) -> BuildResult:
    """Pick the seed file from staging and move it to ``<openwrt>/.config``.

    A single arbitrary file is enough, so recipes do not need to force a
    ``filename``.  If several files are present, ``defconfig`` then
    ``.config`` are used to disambiguate.
    """
    if not os.path.isdir(staging):
        return BuildResult.fatal(f"config seed directory {staging} does not exist")

    candidates: list[str] = []
    for dirpath, _dirnames, filenames in os.walk(staging):
        for filename in filenames:
            path = os.path.join(dirpath, filename)
            if os.path.isfile(path):
                candidates.append(path)
    if not candidates:
        return BuildResult.fatal(
            f"config source produced no file in {staging}"
        )

    def find_named(name: str) -> Optional[str]:
        matches = [
            path for path in candidates if os.path.basename(path) == name
        ]
        if len(matches) > 1:
            raise ValueError(
                f"multiple {name!r} files found: "
                + ", ".join(
                    os.path.relpath(path, staging) for path in matches
                )
            )
        return matches[0] if matches else None

    try:
        chosen = find_named(DEFCONFIG_NAME)
        if chosen is None:
            chosen = find_named(CONFIG_NAME)
    except ValueError as exc:
        return BuildResult.fatal(str(exc))

    if chosen is None:
        if len(candidates) != 1:
            listing = ", ".join(
                os.path.relpath(path, staging) for path in candidates[:20]
            )
            return BuildResult.fatal(
                "config source produced multiple files and none is named "
                f"{DEFCONFIG_NAME!r} or {CONFIG_NAME!r}: {listing}"
            )
        chosen = candidates[0]

    try:
        if os.path.getsize(chosen) == 0:
            return BuildResult.fatal(
                f"config seed {os.path.relpath(chosen, staging)} is empty"
            )
    except OSError as exc:
        return BuildResult.fatal(f"cannot read config seed {chosen}: {exc}")

    destination = os.path.join(openwrt_root, CONFIG_NAME)
    if os.path.isdir(destination):
        return BuildResult.fatal(
            f"{destination} is a directory, cannot replace it with the seed"
        )

    try:
        os.makedirs(openwrt_root, exist_ok=True)
        try:
            os.replace(chosen, destination)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            shutil.copy2(chosen, destination)
            os.unlink(chosen)
    except OSError as exc:
        return BuildResult.fatal(
            f"cannot move config seed to {destination}: {exc}"
        )

    try:
        shutil.rmtree(staging)
    except OSError as exc:
        log.warning("cannot remove config seed directory %s: %s", staging, exc)
    return BuildResult.success()


def write_generated_config(
    root: str,
    *,
    target: str,
    subtarget: str,
    profile: str,
    packages: list[tuple[str, str]],
    seed_required: bool,
) -> BuildResult:
    """Write target/profile/package selections, preserving the seed."""
    path = os.path.join(root, CONFIG_NAME)
    base = ""
    if seed_required:
        if not os.path.isfile(path):
            return BuildResult.fatal(
                f"seed {path} does not exist; prepare config ran?"
            )
        try:
            with open(path, "r", encoding="utf-8") as handle:
                base = handle.read()
        except OSError as exc:
            return BuildResult.fatal(f"cannot read {path}: {exc}")
        if not base.strip():
            return BuildResult.fatal(f"seed {path} is empty")

    slug = profile_slug(profile)
    if not slug:
        return BuildResult.fatal(
            f"profile {profile!r} does not produce a device symbol"
        )

    lines: list[str] = []
    if base:
        lines.append(base.rstrip("\n"))
    lines.append("# generated by openwrt-build")
    lines.append(f"CONFIG_TARGET_{target}=y")
    lines.append(f"CONFIG_TARGET_{target}_{subtarget}=y")
    lines.append(
        f"CONFIG_TARGET_{target}_{subtarget}_DEVICE_{slug}=y"
    )
    for name, _config in packages:
        lines.append(f"CONFIG_PACKAGE_{name}=y")
    for _name, config in packages:
        if config.strip():
            lines.append(config.rstrip("\n"))

    content = "\n".join(lines).rstrip("\n") + "\n"
    return _write_atomic(path, content)


def append_extra_config(root: str, extra: str) -> BuildResult:
    """Append ``extra`` verbatim after a final newline."""
    if not extra.strip():
        return BuildResult.success()

    path = os.path.join(root, CONFIG_NAME)
    if not os.path.isfile(path):
        return BuildResult.fatal(f"{path} does not exist; generate config first")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            content = handle.read()
    except OSError as exc:
        return BuildResult.fatal(f"cannot read {path}: {exc}")

    if content and not content.endswith("\n"):
        content += "\n"
    content += extra
    if not content.endswith("\n"):
        content += "\n"
    return _write_atomic(path, content)


def make_defconfig(root: str) -> BuildResult:
    """Run ``make -s defconfig`` in the OpenWrt tree."""
    proc = make_tools.run_make(root, "defconfig")
    if proc.returncode != 0:
        return BuildResult.fatal(
            run_tools.error_detail(proc, "make -s defconfig")
        )
    if not os.path.isfile(os.path.join(root, CONFIG_NAME)):
        return BuildResult.fatal(
            f"make -s defconfig did not create {CONFIG_NAME}"
        )
    return BuildResult.success()


def _parse_assignments(content: str) -> dict[str, str]:
    assignments: dict[str, str] = {}
    symbol = r"CONFIG_[A-Za-z0-9_.+-]+"
    for raw in content.splitlines():
        line = raw.strip()
        match = re.match(rf"^({symbol})\s*=\s*(.*)$", line)
        if match:
            assignments[match.group(1)] = match.group(2).strip()
            continue
        match = re.match(rf"^#\s*({symbol}) is not set$", line)
        if match:
            assignments[match.group(1)] = "n"
    return assignments


def _declared_assignments(
    packages: list[tuple[str, str]], extra: str
) -> dict[str, str]:
    declared: dict[str, str] = {}
    for _name, config in packages:
        declared.update(_parse_assignments(config))
    declared.update(_parse_assignments(extra))
    return declared


def validate_config(
    root: str,
    *,
    target: str,
    subtarget: str,
    profile: str,
    packages: list[tuple[str, str]],
    extra: str,
) -> BuildResult:
    """Check target/profile/package selections and explicit extra values."""
    path = os.path.join(root, CONFIG_NAME)
    if not os.path.isfile(path):
        return BuildResult.fatal(f"{path} does not exist")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            content = handle.read()
    except OSError as exc:
        return BuildResult.fatal(f"cannot read {path}: {exc}")

    actual = _parse_assignments(content)
    errors: list[str] = []

    def require(symbol: str, expected: str) -> None:
        value = actual.get(symbol)
        if expected == "n":
            if value not in (None, "n"):
                errors.append(
                    f"{symbol}: expected n, got {value!r}"
                )
            return
        if value != expected:
            actual_text = repr(value) if value is not None else "missing"
            errors.append(
                f"{symbol}: expected {expected!r}, got {actual_text}"
            )

    slug = profile_slug(profile)
    if not slug:
        errors.append(f"profile {profile!r} does not produce a device symbol")
    else:
        require(f"CONFIG_TARGET_{target}", "y")
        require(f"CONFIG_TARGET_{target}_{subtarget}", "y")
        require(
            f"CONFIG_TARGET_{target}_{subtarget}_DEVICE_{slug}", "y"
        )
    for name, _config in packages:
        require(f"CONFIG_PACKAGE_{name}", "y")
    for symbol, expected in _declared_assignments(packages, extra).items():
        require(symbol, expected)

    if errors:
        details = "; ".join(errors[:20])
        if len(errors) > 20:
            details += f"; ... ({len(errors) - 20} more)"
        return BuildResult.fatal(f"config validation failed: {details}")
    return BuildResult.success()


def diff_config(root: str, output: str) -> BuildResult:
    """Run OpenWrt's diffconfig.sh and save its output."""
    script = os.path.join(root, "scripts", "diffconfig.sh")
    if not os.path.isfile(script):
        return BuildResult.fatal(f"{script} does not exist")

    with make_tools.gnu_make_env() as env:
        if env is None:
            return BuildResult.fatal(
                "GNU make is not available for diffconfig"
            )
        proc = run_tools.run(
            [script],
            cwd=root,
            timeout=DIFF_TIMEOUT,
            operation="scripts/diffconfig.sh",
            env=env,
        )

    if proc.returncode != 0:
        return BuildResult.fatal(
            run_tools.error_detail(proc, "scripts/diffconfig.sh")
        )
    return _write_atomic(output, proc.stdout)
