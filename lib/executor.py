"""Sequential step executor with retries, scopes, dry-run and CLI."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from typing import Iterable, Optional

from lib.build import (
    BUILD_FAIL_RECOVERABLE,
    BUILD_SUCCESS,
    BuildCtx,
    BuildResult,
    Step,
)

log = logging.getLogger("openwrt-build")


def _resolve_scope(ctx: BuildCtx, step: Step) -> Optional[str]:
    if step.scope is None:
        return None
    target = step.scope(ctx)
    if not os.path.isabs(target):
        target = os.path.join(ctx.getBuildDir(), target)
    return os.path.abspath(target)


def _dry_run_steps(steps: Iterable[Step], ctx: BuildCtx, indent: int = 0) -> None:
    prefix = "  " * indent
    for step in steps:
        scope = _resolve_scope(ctx, step)
        target = scope or ctx.getBuildDir()
        print(f"{prefix}would {step.description} (build_dir={target})")
        if step.children:
            child_ctx = ctx.scoped(scope) if scope else ctx
            _dry_run_steps(step.children, child_ctx, indent + 1)


def _run_leaf(step: Step, ctx: BuildCtx) -> BuildResult:
    attempts = 0
    while True:
        started = time.monotonic()
        try:
            result = step(ctx)
        except Exception as exc:  # noqa: BLE001 - converted into a build result
            log.exception("step %s raised", step.description)
            return BuildResult.fatal(f"{step.description} raised: {exc}")
        elapsed = time.monotonic() - started
        if result.result == BUILD_SUCCESS:
            log.info("%s ... ok (%.1fs)", step.description, elapsed)
            return result
        if result.result == BUILD_FAIL_RECOVERABLE and attempts < ctx.retries:
            attempts += 1
            log.warning(
                "%s ... recoverable failure (%d/%d): %s",
                step.description,
                attempts,
                ctx.retries,
                result.fail_msg,
            )
            continue
        log.error("%s ... failed: %s", step.description, result.fail_msg)
        return result


def execute_steps(steps: Iterable[Step], ctx: BuildCtx) -> BuildResult:
    """Run steps in order, descending into scoped groups."""
    if ctx.dry_run:
        _dry_run_steps(steps, ctx)
        return BuildResult.success()

    for step in steps:
        scope = _resolve_scope(ctx, step)
        run_ctx = ctx
        if scope is not None:
            try:
                os.makedirs(scope, exist_ok=True)
            except OSError as exc:
                return BuildResult.fatal(
                    f"cannot create build directory {scope}: {exc}"
                )
            log.info("enter %s", scope)
            run_ctx = ctx.scoped(scope)

        if step.children:
            result = execute_steps(step.children, run_ctx)
            if result.result != BUILD_SUCCESS:
                return result
            continue

        result = _run_leaf(step, run_ctx)
        if result.result != BUILD_SUCCESS:
            return result

    return BuildResult.success()


def execute(buildable, ctx: BuildCtx) -> int:
    """Execute a buildable and return the process exit code."""
    steps = buildable.getActions()
    if ctx.dry_run:
        print(f"dry-run: {len(steps)} top-level steps, build dir {ctx.getBuildDir()}")
        execute_steps(steps, ctx)
        return BUILD_SUCCESS

    result = execute_steps(steps, ctx)
    if result.result == BUILD_SUCCESS:
        print("done")
    else:
        print(f"failed: {result.fail_msg}", file=sys.stderr)
    return result.result


def _parse_args(argv: Optional[list[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Prepare an OpenWrt source tree, feeds and packages."
    )
    parser.add_argument(
        "--build-dir",
        default=".build",
        help="workspace directory (default: .build)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the plan without creating files or running commands",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=3,
        help="retries for recoverable steps (default: 3)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="show debug logging",
    )
    return parser.parse_args(argv)


def main(buildable, argv: Optional[list[str]] = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(message)s",
    )
    workspace = args.build_dir
    ctx = BuildCtx(
        workspace,
        dry_run=args.dry_run,
        retries=max(0, args.retries),
    )
    return execute(buildable, ctx)
