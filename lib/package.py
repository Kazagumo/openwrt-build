"""Declarative source packages: fetch sources/files, copy and patch."""

from __future__ import annotations

import os
import shutil
import tempfile
from typing import Callable, Optional

from lib.arguments import ArgumentValidator
from lib.build import (
    BUILD_SUCCESS,
    BuildCtx,
    BuildPlanError,
    BuildResult,
    BuildPlanStep,
    BuildPlanTarget,
    BuildTarget,
    ConditionalSteps,
    Step,
    build_step,
)
from lib.tools.archive import archive_kind, extract_archive
from lib.tools.copy import copy_tree_overlay, remove_path
from lib.tools.download import download_file, filename_from_url
from lib.tools.git import fetch_repo
from lib.tools.patch import apply_patch_file, is_applied, list_patch_files

GithubBase = "https://github.com"


def _relative_dest(dest: str) -> str:
    """Validate a build-relative destination and return it normalized.

    An empty destination means "the current build directory" and normalizes
    to ".".  Absolute paths, paths escaping the build directory and paths
    starting with "-" (which git could mistake for an option) are rejected.
    ``fetchFromGit`` treats an *omitted* destination specially (repository
    name); an explicit empty string keeps the current-build-directory meaning.
    """
    if dest is None:
        dest = ""
    dest = ArgumentValidator().validate(dest, "dest", str)

    if os.path.isabs(dest):
        raise ValueError(f"dest must be a relative path, got {dest!r}")

    normalized = os.path.normpath(dest) if dest else "."
    if normalized in (os.pardir, os.curdir):
        if normalized == os.pardir:
            raise ValueError(
                f"dest must stay inside the build directory, got {dest!r}"
            )
    if normalized.startswith(os.pardir + os.sep):
        raise ValueError(
            f"dest must stay inside the build directory, got {dest!r}"
        )
    if normalized.startswith("-"):
        raise ValueError(f"dest must not start with '-', got {dest!r}")
    return normalized


def _validate_filename(filename: str) -> str:
    """Validate a local file name for a downloaded file."""
    filename = ArgumentValidator().validate(
        filename,
        "filename",
        str,
        non_empty=True,
        pattern=r"(?!-)[^/\\\0]+",
    )
    if filename in (os.curdir, os.pardir):
        raise ValueError(f"invalid filename {filename!r}")
    return filename


def _validate_ref(ref: str) -> str:
    return ArgumentValidator().validate(
        ref, "git ref", str, pattern=r"[^\s-]\S*"
    )


def _validate_repo_url(url: str) -> str:
    return ArgumentValidator().validate(
        url, "repository url", str, non_empty=True, pattern=r"\S+"
    )


def _repo_dir_name(url: str) -> str:
    """Derive a clone directory from ``url`` the way ``git clone <url>`` does.

    The last path component is used, with a trailing ``.git`` removed.  The
    scp-like syntax ``[user@]host:path/repo`` is handled as well, so
    ``git@github.com:openwrt/openwrt.git`` yields ``openwrt``.
    """
    trimmed = url.rstrip("/")
    name = trimmed.rsplit("/", 1)[-1]
    if ":" in name:
        name = name.rsplit(":", 1)[-1]
    if name.endswith(".git"):
        name = name[: -len(".git")]
    if name in ("", os.curdir, os.pardir):
        raise ValueError(
            f"cannot derive a destination from repository url {url!r}; "
            "pass dest explicitly"
        )
    return name


def _resolve(ctx: BuildCtx, dest: str) -> str:
    if dest == ".":
        return ctx.getBuildDir()
    return os.path.join(ctx.getBuildDir(), dest)


class PackageSourceCode:
    """Builder for a sequence of deferred source preparation actions."""

    def __init__(self) -> None:
        self.__actions: list[Step] = []
        self._dest: Optional[str] = None

    def _add(self, description: str, run: Callable[[BuildCtx], BuildResult]) -> None:
        self.__actions.append(Step(description, run))

    def getActions(self) -> list[Step]:
        return list(self.__actions)

    def getDest(self) -> Optional[str]:
        """Return the primary source tree directory, relative to build_dir."""
        return self._dest

    def fetchFromGit(
        self,
        repo_url: str,
        dest: Optional[str] = None,
        *,
        commit: str = "",
        tag: str = "",
    ) -> "PackageSourceCode":
        """Fetch a git repository at commit (preferred) or tag.

        When ``dest`` is omitted the directory is named after the repository,
        exactly like ``git clone <url>`` without a destination argument.  An
        explicit ``dest=""`` still means "the current build directory" (used
        by local OpenWrt packages).
        """
        url = _validate_repo_url(repo_url)
        if dest is None:
            dest = _repo_dir_name(url)
        dest_rel = _relative_dest(dest)
        ref = _validate_ref(commit or tag)

        def do_fetch(ctx: BuildCtx) -> BuildResult:
            target = _resolve(ctx, dest_rel)
            return fetch_repo(url, target, ref)

        self._add(f"git fetch {url} @ {ref or 'HEAD'} -> {dest_rel}", do_fetch)
        if self._dest is None:
            self._dest = dest_rel
        return self

    def fetchFromGithub(
        self,
        owner: str,
        repo: str,
        dest: Optional[str] = None,
        *,
        rev: str = "",
    ) -> "PackageSourceCode":
        """Fetch ``owner/repo`` from GitHub; ``dest`` defaults to ``repo``."""
        validator = ArgumentValidator()
        owner = validator.validate(owner, "github owner", str).strip("/")
        repo = validator.validate(repo, "github repo", str).strip("/")
        if not owner or not repo:
            raise ValueError("github owner and repo must not be empty")
        return self.fetchFromGit(
            f"{GithubBase}/{owner}/{repo}.git",
            dest=dest,
            commit=rev,
            tag=rev,
        )

    def fetchUrl(
        self,
        url: str,
        dest: str = "",
        *,
        filename: str = "",
        sha256: str = "",
    ) -> "PackageSourceCode":
        """Download a single file into dest; the file is never unpacked.

        ``dest`` is a build-relative directory (empty means the current build
        directory).  The local name defaults to the last URL path component
        and can be overridden with ``filename``.
        """
        dest_rel = _relative_dest(dest)
        name = _validate_filename(
            filename if filename else filename_from_url(url)
        )

        def do_download(ctx: BuildCtx) -> BuildResult:
            target_dir = _resolve(ctx, dest_rel)
            return download_file(
                url, os.path.join(target_dir, name), sha256=sha256
            )

        self._add(f"download {url} -> {dest_rel}/{name}", do_download)
        return self

    def fetchFromZip(
        self,
        url: str,
        dest: str = "",
        *,
        sha256: str = "",
    ) -> "PackageSourceCode":
        """Download and extract an archive into dest.

        The format is selected from the URL file name: ``.zip``, ``.tar``,
        ``.tar.gz``/``.tgz`` and ``.tar.xz``/``.txz`` are supported.  The
        archive is downloaded to a temporary directory, extracted there after
        path validation, and the extracted tree is merged into ``dest``.  The
        archive itself is not kept.  The name is historical; tar archives are
        supported as well.
        """
        dest_rel = _relative_dest(dest)
        archive_name = _validate_filename(filename_from_url(url))
        kind = archive_kind(archive_name)

        def do_fetch(ctx: BuildCtx) -> BuildResult:
            target_dir = _resolve(ctx, dest_rel)
            with tempfile.TemporaryDirectory(
                prefix="openwrt-build-archive-"
            ) as temporary:
                archive_path = os.path.join(temporary, archive_name)
                result = download_file(url, archive_path, sha256=sha256)
                if result.result != BUILD_SUCCESS:
                    return result

                extracted = os.path.join(temporary, "extracted")
                result = extract_archive(archive_path, extracted, kind=kind)
                if result.result != BUILD_SUCCESS:
                    return result

                try:
                    os.makedirs(target_dir, exist_ok=True)
                    copy_tree_overlay(extracted, target_dir)
                except OSError as exc:
                    return BuildResult.fatal(
                        f"cannot merge {archive_name} into {target_dir}: {exc}"
                    )
            return BuildResult.success()

        self._add(f"download and extract {url} -> {dest_rel}", do_fetch)
        if self._dest is None:
            self._dest = dest_rel
        return self

    def copyFiles(self, source: str, dest: str = "") -> "PackageSourceCode":
        """Copy a local file or directory tree into the build tree."""
        ArgumentValidator().validate(
            source, "source", str, non_empty=True
        )
        source_abs = os.path.abspath(source)
        dest_rel = _relative_dest(dest)

        def do_copy(ctx: BuildCtx) -> BuildResult:
            target = _resolve(ctx, dest_rel)
            operation = f"copy {source_abs} into {target}"

            if not os.path.exists(source_abs):
                return BuildResult.fatal(f"{operation} failed: source does not exist")

            try:
                if os.path.isdir(source_abs):
                    if os.path.lexists(target) and not os.path.isdir(target):
                        remove_path(target)
                    os.makedirs(target, exist_ok=True)
                    copy_tree_overlay(source_abs, target)
                else:
                    if os.path.isdir(target):
                        target = os.path.join(target, os.path.basename(source_abs))
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    shutil.copy2(source_abs, target)
            except OSError as exc:
                return BuildResult.fatal(f"{operation} failed: {exc}")

            return BuildResult.success()

        self._add(f"copy {source_abs} -> {dest_rel}", do_copy)
        return self

    def applyPatches(self, patch: str, dest: str = "") -> "PackageSourceCode":
        """Apply one patch file or a directory of patches to dest."""
        ArgumentValidator().validate(
            patch, "patch", str, non_empty=True
        )
        patch_abs = os.path.abspath(patch)
        dest_rel = _relative_dest(dest)

        def do_apply(ctx: BuildCtx) -> BuildResult:
            target = _resolve(ctx, dest_rel)
            operation = f"apply {patch_abs} in {target}"

            if not os.path.exists(patch_abs):
                return BuildResult.fatal(f"{operation} failed: patch does not exist")
            if not os.path.isdir(target):
                return BuildResult.fatal(
                    f"{operation} failed: destination is not a directory"
                )

            patch_files = list_patch_files(patch_abs)
            if not patch_files:
                return BuildResult.fatal(f"{operation} failed: no patch files found")

            for patch_file in patch_files:
                name = os.path.basename(patch_file)
                if is_applied(patch_file, target):
                    continue
                error = apply_patch_file(patch_file, target)
                if error is not None:
                    return BuildResult.fatal(
                        f"{operation} failed on {name}: {error}"
                    )
            return BuildResult.success()

        self._add(f"apply patches {patch_abs} -> {dest_rel}", do_apply)
        return self


class Package:
    """A named source package with named build targets and step factories."""

    def __init__(
        self,
        name: str,
        src: Optional[PackageSourceCode] = None,
        *,
        depends: tuple[str, ...] = (),
    ) -> None:
        validator = ArgumentValidator()
        validator.validate(name, "package name", str, non_empty=True)
        src = validator.validate(
            src, "src", PackageSourceCode, optional=True, error=TypeError
        )
        self.name = name
        self.src = src
        self.depends = tuple(depends)
        self.buildtarget: list[BuildTarget] = [
            BuildTarget("准备源码", ["获取源码"])
        ]
        self._validate_buildtargets()

    @build_step("获取源码")
    def _source_steps(self) -> list[Step]:
        if self.src is None:
            return []
        return self.src.getActions()

    # -- build targets -------------------------------------------------
    def getBuildTargets(self) -> tuple[BuildTarget, ...]:
        self._validate_buildtargets()
        return tuple(self.buildtarget)

    def getBuildTarget(self, name: str) -> BuildTarget:
        ArgumentValidator().validate(
            name, "build target name", str, non_empty=True
        )
        self._validate_buildtargets()
        for target in self.buildtarget:
            if target.target_name == name:
                return target
        available = ", ".join(target.target_name for target in self.buildtarget)
        raise ValueError(
            f"unknown build target {name!r}; available: {available}"
        )

    def default_buildtarget(self) -> Optional[BuildTarget]:
        if not self.buildtarget:
            return None
        return self.buildtarget[-1]

    def getBuildPlan(
        self, names: list[str], *, collect_errors: bool = False
    ) -> list[BuildPlanTarget | BuildPlanStep | BuildPlanError]:
        """Resolve names into a target/step tree without executing anything.

        Conditional groups are evaluated here, so the returned tree is exactly
        the plan that ``getSteps`` flattens for execution.

        ``collect_errors`` is used by dry-run: a failing step factory or
        condition becomes a :class:`BuildPlanError` entry so the executor can
        render it and continue with the rest of the plan.
        """
        validator = ArgumentValidator()
        names = validator.validate(names, "steps", list, item=str)

        self._validate_buildtargets()
        registry = self._step_registry()
        targets = {
            target.target_name: target for target in self.buildtarget
        }

        def expand(
            name: str, stack: tuple[str, ...]
        ) -> list[BuildPlanTarget | BuildPlanStep | BuildPlanError]:
            try:
                return expand_inner(name, stack)
            except Exception as exc:  # noqa: BLE001 - dry-run diagnostics
                if not collect_errors:
                    raise
                return [BuildPlanError(name, str(exc))]

        def expand_inner(
            name: str, stack: tuple[str, ...]
        ) -> list[BuildPlanTarget | BuildPlanStep | BuildPlanError]:
            validator.validate(
                name, "step or target name", str, non_empty=True
            )
            if name in stack:
                chain = " -> ".join((*stack, name))
                raise ValueError(f"cyclic build target reference: {chain}")
            if name in registry:
                steps = self._factory_steps(name, registry[name])
                if not steps:
                    return []
                return [BuildPlanStep(name, steps)]

            target = targets.get(name)
            if target is None:
                available = sorted(set(registry) | set(targets))
                raise ValueError(
                    f"unknown step or target {name!r}; "
                    f"available: {', '.join(available)}"
                )

            entries: list[
                BuildPlanTarget | BuildPlanStep | BuildPlanError
            ] = []
            for entry in target.target_steps:
                if isinstance(entry, str):
                    entries.extend(expand(entry, (*stack, name)))
                elif isinstance(entry, ConditionalSteps):
                    try:
                        enabled = entry.is_enabled()
                    except Exception as exc:  # noqa: BLE001
                        if not collect_errors:
                            raise
                        entries.append(
                            BuildPlanError(
                                "condition " + ", ".join(entry.steps),
                                str(exc),
                            )
                        )
                        continue
                    if enabled:
                        for child in entry.steps:
                            entries.extend(expand(child, (*stack, name)))
                else:  # pragma: no cover - BuildTarget validates this
                    raise TypeError(
                        f"invalid target entry {entry!r} in {name!r}"
                    )
            return [BuildPlanTarget(name, entries)]

        plan: list[
            BuildPlanTarget | BuildPlanStep | BuildPlanError
        ] = []
        for name in names:
            plan.extend(expand(name, ()))
        return plan

    def getDryRunPlan(
        self, names: list[str]
    ) -> list[BuildPlanTarget | BuildPlanStep | BuildPlanError]:
        """Build a plan for dry-run, keeping expansion errors as entries."""
        try:
            return self.getBuildPlan(names, collect_errors=True)
        except Exception as exc:  # noqa: BLE001 - never abort dry-run
            name = names[0] if names else "plan"
            return [BuildPlanError(str(name), str(exc))]

    def getSteps(self, names: list[str]) -> list[Step]:
        """Expand step names and target names into executable steps."""
        plan = self.getBuildPlan(names)
        return [step for entry in plan for step in entry.iter_steps()]

    def getActions(self) -> list[Step]:
        """Compatibility alias: expand the default build target."""
        target = self.default_buildtarget()
        if target is None:
            return []
        return self.getSteps([target.target_name])

    # -- internals -----------------------------------------------------
    def _step_registry(self) -> dict[str, Callable[[], object]]:
        registry: dict[str, Callable[[], object]] = {}
        for attribute in dir(type(self)):
            member = getattr(type(self), attribute)
            func = getattr(member, "__func__", member)
            name = getattr(func, "__build_step_name__", None)
            if name is None:
                continue
            if name in registry:
                raise ValueError(f"duplicate build step name {name!r}")
            registry[name] = getattr(self, attribute)
        return registry

    def _factory_steps(
        self,
        name: str,
        factory: Callable[[], object],
    ) -> list[Step]:
        try:
            produced = factory()
        except Exception as exc:  # noqa: BLE001 - annotated with step name
            raise ValueError(f"build step {name!r} failed: {exc}") from exc

        if produced is None:
            return []
        if isinstance(produced, Step):
            return [produced]
        if isinstance(produced, (list, tuple)):
            steps = list(produced)
            for step in steps:
                if not isinstance(step, Step):
                    raise TypeError(
                        f"build step {name!r} returned non-Step {step!r}"
                    )
            return steps
        raise TypeError(
            f"build step {name!r} must return Step, list[Step], tuple[Step, ...] "
            f"or None, got {type(produced).__name__}"
        )

    def _validate_buildtargets(self) -> None:
        if not isinstance(self.buildtarget, list):
            raise ValueError("buildtarget must be a list of BuildTarget")
        registry = self._step_registry()
        target_names: set[str] = set()
        seen_targets: set[str] = set()

        for target in self.buildtarget:
            if not isinstance(target, BuildTarget):
                raise ValueError(
                    f"buildtarget entries must be BuildTarget, got {target!r}"
                )
            if target.target_name in target_names:
                raise ValueError(
                    f"duplicate build target {target.target_name!r}"
                )
            if target.target_name in registry:
                raise ValueError(
                    f"build target {target.target_name!r} conflicts with "
                    "a build step name"
                )
            target_names.add(target.target_name)

            for entry in target.target_steps:
                if isinstance(entry, ConditionalSteps):
                    names = entry.steps
                else:
                    names = [entry]
                for name in names:
                    if name in registry or name in seen_targets:
                        continue
                    if name in target_names:
                        raise ValueError(
                            f"build target {target.target_name!r} cannot "
                            f"reference itself"
                        )
                    raise ValueError(
                        f"build target {target.target_name!r} references "
                        f"unknown or forward step/target {name!r}"
                    )

            seen_targets.add(target.target_name)
