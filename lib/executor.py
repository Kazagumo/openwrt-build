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
    BUILD_FATAL,
    BUILD_SUCCESS,
    BuildCtx,
    BuildPlanError,
    BuildPlanStep,
    BuildPlanTarget,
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


def _relative_path(path: str) -> str:
    try:
        relative = os.path.relpath(path)
    except ValueError:
        return path
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return path
    return relative


def _color_enabled() -> bool:
    return (
        sys.stdout.isatty()
        and "NO_COLOR" not in os.environ
        and os.environ.get("TERM") != "dumb"
    )


def _paint(text: str, code: str, enabled: bool) -> str:
    if not enabled:
        return text
    return f"\033[{code}m{text}\033[0m"


def _dry_run_steps(
    steps: Iterable[Step],
    ctx: BuildCtx,
    prefix: str = "",
    *,
    color: bool = False,
) -> None:
    steps = list(steps)
    for index, step in enumerate(steps):
        last = index == len(steps) - 1
        branch = "└─ " if last else "├─ "
        child_prefix = prefix + ("   " if last else "│  ")
        scope = _resolve_scope(ctx, step)
        note = ""
        if (
            step.scope is not None
            and scope is not None
            and scope != ctx.getBuildDir()
        ):
            note = "  " + _paint(
                f"(cwd: {_relative_path(scope)})", "2", color
            )
        print(
            f"{prefix}{branch}{_paint('would', '2', color)} "
            f"{step.description}{note}"
        )
        if step.children:
            child_ctx = ctx.scoped(scope) if scope else ctx
            _dry_run_steps(
                step.children, child_ctx, child_prefix, color=color
            )


def _dry_run_plan(
    entries: Iterable[
        BuildPlanTarget | BuildPlanStep | BuildPlanError
    ],
    ctx: BuildCtx,
    prefix: str = "",
    *,
    top_level: bool = False,
    color: bool = False,
) -> None:
    entries = list(entries)
    for index, entry in enumerate(entries):
        last = index == len(entries) - 1
        if top_level:
            line_prefix = ""
            child_prefix = ""
        else:
            branch = "└─ " if last else "├─ "
            line_prefix = prefix + branch
            child_prefix = prefix + ("   " if last else "│  ")

        if isinstance(entry, BuildPlanError):
            print(
                f"{line_prefix}{_paint('error:', '1;31', color)} "
                f"{_paint(entry.step_name, '1;31', color)}: "
                f"{entry.message}"
            )
            continue

        if isinstance(entry, BuildPlanTarget):
            suffix = ""
            if not entry.entries:
                suffix = "  " + _paint(
                    "(no enabled steps)", "2", color
                )
            print(
                f"{line_prefix}{_paint('target', '2', color)} "
                f"{_paint(entry.target_name, '1;36', color)}{suffix}"
            )
            _dry_run_plan(
                entry.entries, ctx, child_prefix, color=color
            )
            continue

        print(f"{line_prefix}{_paint(entry.step_name, '1', color)}")
        _dry_run_steps(entry.steps, ctx, child_prefix, color=color)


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


def _select_build_target(buildable, target_name: Optional[str]):
    if target_name is None:
        target = buildable.default_buildtarget()
        if target is None:
            raise ValueError("no build targets are declared")
        return target
    return buildable.getBuildTarget(target_name)


def execute(buildable, ctx: BuildCtx, target_name: Optional[str] = None) -> int:
    """Execute one build target and return the process exit code."""
    try:
        target = _select_build_target(buildable, target_name)
        if ctx.dry_run and hasattr(buildable, "getDryRunPlan"):
            plan = buildable.getDryRunPlan([target.target_name])
        else:
            plan = buildable.getBuildPlan([target.target_name])
        steps = [step for entry in plan for step in entry.iter_steps()]
    except (TypeError, ValueError) as exc:
        print(f"failed: {exc}", file=sys.stderr)
        return BUILD_FATAL

    if ctx.dry_run:
        color = _color_enabled()
        target_count = sum(
            1
            for entry in plan
            if isinstance(entry, BuildPlanTarget)
            for _ in entry.iter_targets()
        )
        target_label = "target" if target_count == 1 else "targets"
        step_label = "step" if len(steps) == 1 else "steps"
        print(
            f"{_paint('dry-run:', '1', color)} target "
            f"{_paint(target.target_name, '1;36', color)} "
            f"({target_count} {target_label}, {len(steps)} {step_label})"
        )
        print(
            f"{_paint('build dir:', '2', color)} "
            f"{_relative_path(ctx.getBuildDir())}"
        )
        _dry_run_plan(plan, ctx, top_level=True, color=color)
        return BUILD_SUCCESS

    result = execute_steps(steps, ctx)
    if result.result == BUILD_SUCCESS:
        print(f"done: {target.target_name}")
    else:
        print(f"failed: {result.fail_msg}", file=sys.stderr)
    return result.result


def _parse_args(
    argv: Optional[list[str]],
    target_names: list[str],
) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Prepare an OpenWrt source tree, feeds and packages."
    )
    parser.add_argument(
        "--build-dir",
        default=".build",
        help="workspace directory (default: .build)",
    )
    target_kwargs = {}
    if target_names:
        target_kwargs["choices"] = target_names
        target_kwargs["default"] = target_names[-1]
    parser.add_argument(
        "--target",
        "-t",
        help="build target to execute (default: last declared target)",
        **target_kwargs,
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


def callBuildTarget(
    buildable,
    target_name: Optional[str] = None,
    *,
    argv: Optional[list[str]] = None,
) -> int:
    """Command line entry point: select and execute one build target."""
    target_names = [
        target.target_name for target in getattr(buildable, "buildtarget", [])
    ]
    args = _parse_args(argv, target_names)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(message)s",
    )
    ctx = BuildCtx(
        args.build_dir,
        dry_run=args.dry_run,
        retries=max(0, args.retries),
    )
    selected = target_name if target_name is not None else args.target
    return execute(buildable, ctx, selected)


def main(buildable, argv: Optional[list[str]] = None) -> int:
    """Compatibility wrapper for :func:`callBuildTarget`."""
    return callBuildTarget(buildable, argv=argv)
