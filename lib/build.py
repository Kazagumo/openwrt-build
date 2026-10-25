"""Core primitives shared by the build model and the executor."""

from __future__ import annotations

import os
from typing import Callable, Iterator, Optional

from lib.arguments import ArgumentValidator

BUILD_SUCCESS = 0
BUILD_FAIL_RECOVERABLE = 1      # retry the current step
BUILD_FAIL_UNRECOVERABLE = 2    # fix the recipe, then rerun the task
BUILD_FATAL = 3                 # environment/configuration error, abort


class BuildResult:
    """Outcome of a build step plus the step used to retry it."""

    def __init__(
        self,
        state: int = BUILD_SUCCESS,
        retry_step: Optional[Callable[..., "BuildResult"]] = None,
        fail_msg: str = "",
    ) -> None:
        self.result = state
        self.retry_step = retry_step
        self.fail_msg = fail_msg

    @classmethod
    def success(cls) -> "BuildResult":
        return cls(BUILD_SUCCESS)

    @classmethod
    def recoverable(cls, fail_msg: str = "") -> "BuildResult":
        return cls(BUILD_FAIL_RECOVERABLE, fail_msg=fail_msg)

    @classmethod
    def unrecoverable(cls, fail_msg: str = "") -> "BuildResult":
        return cls(BUILD_FAIL_UNRECOVERABLE, fail_msg=fail_msg)

    @classmethod
    def fatal(cls, fail_msg: str = "") -> "BuildResult":
        return cls(BUILD_FATAL, fail_msg=fail_msg)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"BuildResult(result={self.result!r}, "
            f"fail_msg={self.fail_msg!r})"
        )


class ConditionalSteps:
    """One condition guarding an ordered group of step or target names.

    ``when`` may be a bool or a zero-argument callable (typically a bound
    method such as ``self.needs_feeds``).  It is evaluated once per
    ``getSteps`` expansion when this entry is reached.
    """

    def __init__(
        self,
        steps: list[str],
        *,
        when: Callable[[], bool] | bool = True,
    ) -> None:
        validator = ArgumentValidator()
        steps = list(
            validator.validate(
                steps, "conditional steps", list, item=str, non_empty=True
            )
        )
        for step in steps:
            validator.validate(
                step, "conditional step name", str, non_empty=True
            )
        if not isinstance(when, bool) and not callable(when):
            raise ValueError("conditional 'when' must be a bool or a callable")
        self.steps = steps
        self.when = when

    def is_enabled(self) -> bool:
        """Evaluate the condition and require an actual bool result."""
        try:
            value = self.when() if callable(self.when) else self.when
        except Exception as exc:  # noqa: BLE001 - reported with step context
            raise ValueError(
                f"condition for steps {self.steps!r} raised: {exc}"
            ) from exc
        if not isinstance(value, bool):
            raise TypeError(
                f"condition for steps {self.steps!r} must return bool, "
                f"got {type(value).__name__}"
            )
        return value

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        name = getattr(self.when, "__name__", repr(self.when))
        return f"ConditionalSteps(when={name}, steps={self.steps!r})"


class BuildTarget:
    """A named group of step names, target names and conditional groups."""

    def __init__(
        self,
        target_name: str,
        target_steps: list[str | ConditionalSteps],
    ) -> None:
        validator = ArgumentValidator()
        validator.validate(
            target_name, "build target name", str, non_empty=True
        )
        entries = list(
            validator.validate(
                target_steps,
                "build target steps",
                list,
                item=(str, ConditionalSteps),
                non_empty=True,
            )
        )
        for entry in entries:
            if isinstance(entry, str):
                validator.validate(
                    entry, "build target step name", str, non_empty=True
                )
        self.target_name = target_name
        self.target_steps = entries

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"BuildTarget({self.target_name!r}, "
            f"target_steps={self.target_steps!r})"
        )


_BUILD_STEP_ATTR = "__build_step_name__"


def build_step(name: str):
    """Mark a method as a named step factory for BuildTarget declarations."""
    ArgumentValidator().validate(
        name, "build step name", str, non_empty=True
    )

    def decorate(func):
        if not callable(func):
            raise TypeError("build_step can only decorate callables")
        existing = getattr(func, _BUILD_STEP_ATTR, None)
        if existing is not None and existing != name:
            raise ValueError(
                f"method is already registered as {existing!r}"
            )
        setattr(func, _BUILD_STEP_ATTR, name)
        return func

    return decorate


class Step:
    """A deferred build action.

    ``scope`` optionally returns the directory the action must run in; the
    executor creates it and switches ``BuildCtx`` before running ``run`` or
    the ``children`` steps.  A step either has a ``run`` callable or children,
    never neither.
    """

    def __init__(
        self,
        description: str,
        run: Optional[Callable[["BuildCtx"], BuildResult]] = None,
        *,
        scope: Optional[Callable[["BuildCtx"], str]] = None,
        children: tuple["Step", ...] = (),
    ) -> None:
        ArgumentValidator().validate(
            description, "step description", str, non_empty=True
        )
        if run is None and not children:
            raise ValueError(f"step {description!r} has no action")
        self.description = description
        self.run = run
        self.scope = scope
        self.children = tuple(children)

    def __call__(self, ctx: "BuildCtx") -> BuildResult:
        if self.run is None:
            raise RuntimeError(f"step {self.description!r} is a group step")
        return self.run(ctx)


class BuildPlanStep:
    """A named step group in a resolved build plan."""

    def __init__(self, step_name: str, steps: list[Step]) -> None:
        self.step_name = step_name
        self.steps = tuple(steps)

    def iter_steps(self) -> Iterator[Step]:
        yield from self.steps

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"BuildPlanStep({self.step_name!r}, {len(self.steps)} steps)"


class BuildPlanError:
    """A step that could not be expanded during a dry-run.

    The executor renders this entry in red and continues with the remaining
    steps instead of aborting the whole plan.
    """

    def __init__(self, step_name: str, message: str) -> None:
        self.step_name = step_name
        self.message = message

    def iter_steps(self) -> Iterator[Step]:
        return iter(())

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"BuildPlanError({self.step_name!r}, {self.message!r})"
        )


class BuildPlanTarget:
    """A resolved target node with ordered child steps and target nodes."""

    def __init__(
        self,
        target_name: str,
        entries: list[
            "BuildPlanStep | BuildPlanTarget | BuildPlanError"
        ],
    ) -> None:
        self.target_name = target_name
        self.entries = tuple(entries)

    def iter_steps(self) -> Iterator[Step]:
        for entry in self.entries:
            yield from entry.iter_steps()

    def iter_targets(self) -> Iterator["BuildPlanTarget"]:
        yield self
        for entry in self.entries:
            if isinstance(entry, BuildPlanTarget):
                yield from entry.iter_targets()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"BuildPlanTarget({self.target_name!r}, {len(self.entries)} entries)"


class BuildCtx:
    """Execution context: workspace root, current build directory, options."""

    def __init__(
        self,
        workspace: str = ".build",
        *,
        build_dir: Optional[str] = None,
        dry_run: bool = False,
        retries: int = 3,
    ) -> None:
        validator = ArgumentValidator()
        validator.validate(workspace, "workspace", str, non_empty=True)
        validator.validate(retries, "retries", int)
        if retries < 0:
            raise ValueError("retries must not be negative")

        self._workspace = os.path.abspath(workspace)
        if build_dir is None:
            self._build_dir = os.path.join(self._workspace, "src")
        else:
            self._build_dir = os.path.abspath(build_dir)
        self.dry_run = dry_run
        self.retries = retries

    def getWorkspace(self) -> str:
        return self._workspace

    def getBuildDir(self) -> str:
        return self._build_dir

    def scoped(self, build_dir: str) -> "BuildCtx":
        """Return a new context whose build directory is ``build_dir``."""
        ArgumentValidator().validate(
            build_dir, "build_dir", str, non_empty=True
        )
        if not os.path.isabs(build_dir):
            build_dir = os.path.join(self._build_dir, build_dir)
        return BuildCtx(
            self._workspace,
            build_dir=os.path.abspath(build_dir),
            dry_run=self.dry_run,
            retries=self.retries,
        )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"BuildCtx(workspace={self._workspace!r}, "
            f"build_dir={self._build_dir!r}, dry_run={self.dry_run!r})"
        )


def iter_steps(steps: list[Step]) -> Iterator[Step]:
    """Yield every step, descending into children."""
    for step in steps:
        yield step
        if step.children:
            yield from iter_steps(list(step.children))
