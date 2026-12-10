"""The OpenWrt build target: source tree, feeds and package validation."""

from __future__ import annotations

import logging
import os
from typing import Iterable, Optional

from lib.arguments import ArgumentValidator
from lib.build import (
    BuildCtx,
    BuildResult,
    BuildTarget,
    ConditionalSteps,
    Step,
    build_step,
)
from lib.package import Package, PackageSourceCode
from lib.tools import make as make_tools
from lib.tools import run as run_tools
from lib.tools.copy import remove_path
from lib.tools.git import is_tracked

from . import config as config_tools
from .feeds import (
    LOCAL_FEED,
    Feed,
    Feeds,
    PackageIndex,
    PackageLookupError,
    feed_source_steps,
)
from .package import FeedPackages, OpenWrtPackage

log = logging.getLogger("openwrt-build")


def _validate_component(value: str, label: str) -> str:
    return ArgumentValidator().validate(
        value, label, str, non_empty=True, pattern=r"[^/\s]+"
    )


class OpenWrt(Package):
    def __init__(
        self,
        src: PackageSourceCode,
        *,
        target: str = "",
        subtarget: str = "",
        profile: str = "",
        config: Optional[PackageSourceCode] = None,
        extraConfig: str = "",
        output: str = "",
        feeds: Iterable = (),
        packages: Iterable = (),
        buildEnv: Optional[object] = None,
    ) -> None:
        validator = ArgumentValidator()
        src = validator.validate(
            src, "src", PackageSourceCode, error=TypeError
        )
        if src.getDest() is None:
            raise ValueError(
                "OpenWrt src must fetch a directory"
            )
        target = _validate_component(target, "target")
        subtarget = _validate_component(subtarget, "subtarget")
        profile = validator.validate(
            profile, "profile", str, non_empty=True
        )
        config = validator.validate(
            config,
            "config",
            PackageSourceCode,
            optional=True,
            error=TypeError,
        )
        if config is not None and not config.getActions():
            raise ValueError("config source has no actions")
        extraConfig = validator.validate(
            extraConfig, "extraConfig", str, error=TypeError
        )
        output = validator.validate(
            output, "output", str, error=TypeError
        ).strip()
        buildEnv = _validate_build_env(buildEnv)

        super().__init__("openwrt", src)

        self.target = target
        self.subtarget = subtarget
        self.profile = profile
        self.config = config
        self.extraConfig = extraConfig
        self.buildEnv = buildEnv
        feeds = validator.validate(
            list(feeds), "feeds", list, item=Feed, error=TypeError
        )
        self.feeds = tuple(feeds)

        self.packages = self._flatten(packages)
        validator.validate(
            [pkg.name for pkg in self.packages],
            "package declarations",
            list,
            item=str,
            unique=True,
        )

        self.output = self._resolve_output(output)
        self.jobs = os.cpu_count() or 1

        declared_feeds = {feed.name for feed in self.feeds}
        if declared_feeds:
            for pkg in self.packages:
                if pkg.feed is not None and pkg.feed not in declared_feeds:
                    raise ValueError(
                        f"package {pkg.name!r} uses feed {pkg.feed!r}, "
                        f"which is not declared"
                    )

        self.buildtarget = [
            BuildTarget(
                target_name="准备源码",
                target_steps=[
                    "获取源码",
                    "校验目标",
                    ConditionalSteps(
                        when=self.has_config,
                        steps=["准备配置源"],
                    ),
                    ConditionalSteps(
                        when=self.has_overrides,
                        steps=["暂存覆盖包"],
                    ),
                ],
            ),
            BuildTarget(
                target_name="更新/安装Feeds",
                target_steps=[
                    ConditionalSteps(
                        when=self.needs_feeds,
                        steps=["写入Feeds配置", "更新Feeds"],
                    ),
                    ConditionalSteps(
                        when=self.has_feed_sources,
                        steps=["修改Feeds源码"],
                    ),
                    ConditionalSteps(
                        when=self.has_feeds,
                        steps=["校验Feeds提交"],
                    ),
                    ConditionalSteps(
                        when=self.has_feed_packages,
                        steps=["安装Feeds包"],
                    ),
                    ConditionalSteps(
                        when=self.has_overrides,
                        steps=["安装覆盖包"],
                    ),
                    ConditionalSteps(
                        when=self.has_normal_local_packages,
                        steps=["准备本地包"],
                    ),
                    ConditionalSteps(
                        when=self.has_packages,
                        steps=["生成包索引", "校验包"],
                    ),
                ],
            ),
            BuildTarget(
                target_name="配置",
                target_steps=[
                    ConditionalSteps(
                        when=self.has_config,
                        steps=["准备Seed配置"],
                    ),
                    "生成配置",
                    ConditionalSteps(
                        when=self.has_extra_config,
                        steps=["追加ExtraConfig"],
                    ),
                    "make defconfig",
                    "校验配置",
                    "生成配置Diff",
                ],
            ),
            BuildTarget(
                target_name="编译",
                target_steps=[
                    "准备源码",
                    "更新/安装Feeds",
                    "配置",
                    ConditionalSteps(
                        when=self.has_build_env,
                        steps=["准备构建工具链"],
                    ),
                    "下载源码包",
                    "编译固件",
                    ConditionalSteps(
                        when=self.has_output,
                        steps=["链接输出"],
                    ),
                ],
            ),
        ]

        self._validate_buildtargets()

    def _resolve_output(self, output: str) -> str:
        package_outputs = {
            pkg.output for pkg in self.packages if pkg.output
        }
        if output:
            conflicting = package_outputs - {output}
            if conflicting:
                raise ValueError(
                    "OpenWrt output conflicts with package output: "
                    + ", ".join(sorted(conflicting))
                )
            return output
        if len(package_outputs) > 1:
            raise ValueError(
                "multiple packages declare different outputs: "
                + ", ".join(sorted(package_outputs))
            )
        return next(iter(package_outputs), "")

    @staticmethod
    def _flatten(packages: Iterable) -> tuple[OpenWrtPackage, ...]:
        validator = ArgumentValidator()
        result: list[OpenWrtPackage] = []
        for item in packages:
            validator.validate(
                item,
                "packages entry",
                (FeedPackages, OpenWrtPackage, str),
                error=TypeError,
            )
            if isinstance(item, FeedPackages):
                result.extend(item.expand())
            elif isinstance(item, OpenWrtPackage):
                result.append(item)
            else:
                result.append(OpenWrtPackage(item))
        return tuple(result)

    def feed_packages(self) -> tuple[OpenWrtPackage, ...]:
        return tuple(pkg for pkg in self.packages if pkg.kind == "feed")

    def local_packages(self) -> tuple[OpenWrtPackage, ...]:
        return tuple(pkg for pkg in self.packages if pkg.is_local())

    def local_override_packages(self) -> tuple[OpenWrtPackage, ...]:
        return tuple(pkg for pkg in self.packages if pkg.is_local_override())

    # -- helpers -------------------------------------------------------
    @staticmethod
    def _root(ctx: BuildCtx, src: PackageSourceCode) -> str:
        dest = src.getDest()
        if dest is None:
            raise RuntimeError("OpenWrt source directory is unknown")
        return os.path.join(ctx.getBuildDir(), dest)

    def _feeds(self, ctx: BuildCtx) -> Feeds:
        return Feeds(self._root(ctx, self.src), ctx.getWorkspace(), self.feeds)

    def _install_groups(self) -> dict[tuple[str, bool], list[str]]:
        groups: dict[tuple[str, bool], list[str]] = {}
        for pkg in self.feed_packages():
            assert pkg.feed is not None
            groups.setdefault((pkg.feed, pkg.override), []).append(pkg.name)
        return groups

    def _resolved_config_packages(
        self, ctx: BuildCtx
    ) -> tuple[list[tuple[str, str]], Optional[BuildResult]]:
        """Resolve declared names to concrete ``CONFIG_PACKAGE_*`` symbols."""
        if not self.packages:
            return [], None
        try:
            index = self._feeds(ctx).packageinfo()
        except FileNotFoundError as exc:
            return [], BuildResult.fatal(str(exc))

        packages: list[tuple[str, str]] = []
        for pkg in self.packages:
            try:
                name = pkg.config_name(index)
            except PackageLookupError as exc:
                return [], BuildResult.fatal(
                    f"package {pkg.name!r}: {exc}"
                )
            if name != pkg.name:
                log.warning(
                    "package %r is virtual; selecting %r for CONFIG_PACKAGE",
                    pkg.name,
                    name,
                )
            packages.append((name, pkg.config))
        return packages, None

    # -- conditions ----------------------------------------------------
    def has_config(self) -> bool:
        return self.config is not None

    def has_feeds(self) -> bool:
        return bool(self.feeds)

    def has_feed_packages(self) -> bool:
        return bool(self.feed_packages())

    def has_feed_sources(self) -> bool:
        return any(feed.has_source for feed in self.feeds)

    def has_overrides(self) -> bool:
        return bool(self.local_override_packages())

    def has_normal_local_packages(self) -> bool:
        return any(
            not pkg.is_local_override() for pkg in self.local_packages()
        )

    def has_packages(self) -> bool:
        return bool(self.packages)

    def has_extra_config(self) -> bool:
        return bool(self.extraConfig.strip())

    def has_output(self) -> bool:
        return bool(self.output)

    def has_build_env(self) -> bool:
        return self.buildEnv is not None

    def needs_feeds(self) -> bool:
        return (
            self.has_feeds()
            or self.has_feed_packages()
            or self.has_overrides()
        )

    # -- step factories ------------------------------------------------
    @build_step("校验目标")
    def _layout_steps(self) -> list[Step]:
        def check(ctx: BuildCtx) -> BuildResult:
            root = self._root(ctx, self.src)
            target_dir = os.path.join(root, "target", "linux", self.target)
            if not os.path.isdir(target_dir):
                return BuildResult.fatal(
                    f"unknown OpenWrt target {self.target!r}: "
                    f"{target_dir} does not exist"
                )
            # A subtarget is described by target.mk, not by a Makefile:
            # target/linux/<target>/Makefile lists subtargets, while
            # target/linux/<target>/<subtarget>/target.mk implements one.
            target_mk = os.path.join(target_dir, self.subtarget, "target.mk")
            if not os.path.isfile(target_mk):
                return BuildResult.fatal(
                    f"unknown OpenWrt subtarget {self.target}/{self.subtarget}: "
                    f"{target_mk} does not exist"
                )
            return BuildResult.success()

        return [
            Step(f"verify target {self.target}/{self.subtarget}", check)
        ]

    @build_step("准备配置源")
    def _config_steps(self) -> list[Step]:
        if self.config is None:
            return []

        def seed_dir(ctx: BuildCtx) -> str:
            return os.path.join(ctx.getWorkspace(), config_tools.SEED_DIR)

        def clean(ctx: BuildCtx) -> BuildResult:
            path = seed_dir(ctx)
            try:
                if os.path.lexists(path):
                    remove_path(path)
            except OSError as exc:
                return BuildResult.fatal(
                    f"cannot clean config seed directory {path}: {exc}"
                )
            return BuildResult.success()

        return [
            Step("clean config seed", clean),
            Step(
                "prepare config",
                scope=seed_dir,
                children=tuple(self.config.getActions()),
            ),
        ]

    @build_step("准备Seed配置")
    def _prepare_seed_steps(self) -> list[Step]:
        if self.config is None:
            return []

        def prepare(ctx: BuildCtx) -> BuildResult:
            staging = os.path.join(
                ctx.getWorkspace(), config_tools.SEED_DIR
            )
            return config_tools.prepare_seed_config(
                staging, self._root(ctx, self.src)
            )

        return [Step("prepare seed config", prepare)]

    @build_step("生成配置")
    def _generate_config_steps(self) -> list[Step]:
        def generate(ctx: BuildCtx) -> BuildResult:
            packages, error = self._resolved_config_packages(ctx)
            if error is not None:
                return error
            return config_tools.write_generated_config(
                self._root(ctx, self.src),
                target=self.target,
                subtarget=self.subtarget,
                profile=self.profile,
                packages=packages,
                seed_required=self.config is not None,
            )

        return [Step("generate .config", generate)]

    @build_step("追加ExtraConfig")
    def _append_extra_config_steps(self) -> list[Step]:
        if not self.has_extra_config():
            return []

        def append(ctx: BuildCtx) -> BuildResult:
            return config_tools.append_extra_config(
                self._root(ctx, self.src), self.extraConfig
            )

        return [Step("append extra config", append)]

    @build_step("make defconfig")
    def _defconfig_steps(self) -> list[Step]:
        return [
            Step(
                "make -s defconfig",
                lambda ctx: config_tools.make_defconfig(
                    self._root(ctx, self.src)
                ),
            )
        ]

    @build_step("校验配置")
    def _validate_config_steps(self) -> list[Step]:
        def validate(ctx: BuildCtx) -> BuildResult:
            packages, error = self._resolved_config_packages(ctx)
            if error is not None:
                return error
            return config_tools.validate_config(
                self._root(ctx, self.src),
                target=self.target,
                subtarget=self.subtarget,
                profile=self.profile,
                packages=packages,
                extra=self.extraConfig,
            )

        return [Step("validate .config", validate)]

    @build_step("生成配置Diff")
    def _config_diff_steps(self) -> list[Step]:
        def diff(ctx: BuildCtx) -> BuildResult:
            output = os.path.join(
                ctx.getWorkspace(), config_tools.DIFF_NAME
            )
            return config_tools.diff_config(
                self._root(ctx, self.src), output
            )

        return [Step("generate config diff", diff)]

    @build_step("准备构建工具链")
    def _build_env_steps(self) -> list[Step]:
        if self.buildEnv is None:
            return []

        def prepare(ctx: BuildCtx) -> BuildResult:
            return self.buildEnv.prepare(ctx)

        return [Step("prepare build toolchain", prepare)]

    @build_step("下载源码包")
    def _download_steps(self) -> list[Step]:
        return [
            Step(
                f"make download -j {self.jobs}",
                self._make_download,
            )
        ]

    @build_step("编译固件")
    def _compile_steps(self) -> list[Step]:
        return [
            Step(f"make -j {self.jobs}", self._make_firmware)
        ]

    @build_step("链接输出")
    def _link_output_steps(self) -> list[Step]:
        if not self.has_output():
            return []
        return [Step("link openwrt/bin to output", self._link_output)]

    @build_step("暂存覆盖包")
    def _local_override_steps(self) -> list[Step]:
        return [
            self._local_override_step(pkg)
            for pkg in self.local_override_packages()
        ]

    @build_step("写入Feeds配置")
    def _write_conf_steps(self) -> list[Step]:
        def write(ctx: BuildCtx) -> BuildResult:
            local_dir: Optional[str] = None
            if self.local_override_packages():
                local_dir = os.path.join(ctx.getWorkspace(), "local-feeds")
            return self._feeds(ctx).write_conf(local_dir)

        return [Step("write feeds.conf", write)]

    @build_step("更新Feeds")
    def _update_steps(self) -> list[Step]:
        return [
            Step("feeds update -a", lambda ctx: self._feeds(ctx).update())
        ]

    @build_step("修改Feeds源码")
    def _feed_source_steps(self) -> list[Step]:
        return feed_source_steps(
            self.feeds, root_of=lambda ctx: self._root(ctx, self.src)
        )

    @build_step("校验Feeds提交")
    def _verify_steps(self) -> list[Step]:
        return [
            Step(
                "verify pinned feed commits",
                lambda ctx: self._feeds(ctx).verify_commits(),
            )
        ]

    @build_step("安装Feeds包")
    def _install_steps(self) -> list[Step]:
        groups = self._install_groups()
        if not groups:
            return []

        def install(ctx: BuildCtx) -> BuildResult:
            feeds = self._feeds(ctx)
            problems: list[str] = []
            for (feed, override), names in groups.items():
                problems.extend(feeds.check_install(feed, names))
            if problems:
                details = "\n".join(f"  {problem}" for problem in problems)
                return BuildResult.fatal(
                    "cannot install declared feed packages:\n" + details
                )

            for (feed, override), names in groups.items():
                log.info(
                    "installing %s from feed %s (override=%s)",
                    names,
                    feed,
                    override,
                )
                result = feeds.install(feed, names, override=override)
                if result.result != 0:
                    return result
            return BuildResult.success()

        return [Step("feeds install declared packages", install)]

    @build_step("安装覆盖包")
    def _install_overrides_steps(self) -> list[Step]:
        names = tuple(pkg.name for pkg in self.local_override_packages())
        if not names:
            return []

        def install(ctx: BuildCtx) -> BuildResult:
            return self._feeds(ctx).install(
                LOCAL_FEED, names, override=True
            )

        return [Step(f"feeds install -f -p {LOCAL_FEED}", install)]

    @build_step("准备本地包")
    def _local_package_steps(self) -> list[Step]:
        steps: list[Step] = []
        for pkg in self.local_packages():
            if pkg.is_local_override():
                continue
            steps.append(self._target_check_step(pkg))
            steps.append(self._local_package_step(pkg))
        return steps

    @build_step("生成包索引")
    def _prepare_tmpinfo_steps(self) -> list[Step]:
        return [
            Step(
                "make -s prepare-tmpinfo",
                lambda ctx: self._feeds(ctx).prepare_tmpinfo(),
            )
        ]

    @build_step("校验包")
    def _validate_steps(self) -> list[Step]:
        def validate(ctx: BuildCtx) -> BuildResult:
            return validate_packages(
                self, self._root(ctx, self.src), ctx.getWorkspace()
            )

        return [Step("validate packages", validate)]

    # -- step helpers --------------------------------------------------
    def _local_package_step(self, pkg: OpenWrtPackage) -> Step:
        def scope(ctx: BuildCtx) -> str:
            return os.path.join(
                self._root(ctx, self.src), "package", pkg.name
            )

        return Step(
            f"prepare package {pkg.name}",
            scope=scope,
            children=tuple(pkg.getActions()),
        )

    def _run_make_step(
        self, ctx: BuildCtx, label: str, *args: str
    ) -> BuildResult:
        root = self._root(ctx, self.src)
        env: Optional[dict[str, str]] = None
        if self.buildEnv is not None:
            env = self.buildEnv.env(ctx)
        proc = make_tools.run_make(
            root,
            *args,
            timeout=None,
            silent=False,
            forward_stdout=True,
            env=env,
        )
        if proc.returncode != 0:
            return BuildResult.fatal(
                run_tools.error_detail(proc, label, program="make")
            )
        return BuildResult.success()

    def _make_download(self, ctx: BuildCtx) -> BuildResult:
        return self._run_make_step(
            ctx,
            f"make download -j {self.jobs}",
            "download",
            "-j",
            str(self.jobs),
        )

    def _make_firmware(self, ctx: BuildCtx) -> BuildResult:
        return self._run_make_step(
            ctx,
            f"make -j {self.jobs}",
            "-j",
            str(self.jobs),
        )

    def _link_output(self, ctx: BuildCtx) -> BuildResult:
        if not self.has_output():
            return BuildResult.success()

        root = self._root(ctx, self.src)
        bin_dir = os.path.join(root, "bin")
        if not os.path.isdir(bin_dir):
            return BuildResult.fatal(
                f"OpenWrt bin directory does not exist: {bin_dir}"
            )

        output_root = os.path.abspath(
            os.path.expanduser(self.output)
        )
        try:
            os.makedirs(output_root, exist_ok=True)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot create output directory {output_root}: {exc}"
            )

        link_path = os.path.join(output_root, "bin")
        if os.path.lexists(link_path):
            if os.path.isdir(link_path) and not os.path.islink(link_path):
                return BuildResult.fatal(
                    f"output bin path is an existing directory: {link_path}"
                )
            try:
                os.unlink(link_path)
            except OSError as exc:
                return BuildResult.fatal(
                    f"cannot replace output symlink {link_path}: {exc}"
                )

        try:
            os.symlink(bin_dir, link_path, target_is_directory=True)
        except OSError as exc:
            return BuildResult.fatal(
                f"cannot link {link_path} to {bin_dir}: {exc}"
            )
        log.info("OpenWrt bin -> %s", link_path)
        return BuildResult.success()

    def _local_override_step(self, pkg: OpenWrtPackage) -> Step:
        def scope(ctx: BuildCtx) -> str:
            return os.path.join(ctx.getWorkspace(), "local-feeds", pkg.name)

        return Step(
            f"stage local override {pkg.name}",
            scope=scope,
            children=tuple(pkg.getActions()),
        )

    def _target_check_step(self, pkg: OpenWrtPackage) -> Step:
        def check(ctx: BuildCtx) -> BuildResult:
            root = self._root(ctx, self.src)
            makefile = f"package/{pkg.name}/Makefile"
            if os.path.isdir(os.path.join(root, "package", pkg.name)) and is_tracked(
                root, makefile
            ):
                return BuildResult.fatal(
                    f"package {pkg.name!r} would overwrite tracked core package "
                    f"at {makefile}; declare override=True to use the local feed"
                )
            return BuildResult.success()

        return Step(f"check package target {pkg.name}", check)


def _validate_build_env(build_env: Optional[object]) -> Optional[object]:
    """Validate the optional build-environment hook.

    The object must expose ``prepare(ctx) -> BuildResult`` and
    ``env(ctx) -> dict[str, str]``; anything else is a recipe bug.
    """
    if build_env is None:
        return None
    prepare = getattr(build_env, "prepare", None)
    env = getattr(build_env, "env", None)
    if not callable(prepare) or not callable(env):
        raise TypeError(
            "buildEnv must provide callable prepare(ctx) and env(ctx)"
        )
    return build_env


def validate_packages(
    buildable: OpenWrt, openwrt_root: str, workspace: str
) -> BuildResult:
    feeds = Feeds(openwrt_root, workspace, buildable.feeds)
    try:
        index: PackageIndex = feeds.packageinfo()
    except FileNotFoundError as exc:
        return BuildResult.fatal(str(exc))

    duplicates = index.duplicates()
    if duplicates:
        details = "; ".join(
            f"{name}: " + ", ".join(entry.source_makefile for entry in entries)
            for name, entries in sorted(duplicates.items())
        )
        return BuildResult.fatal(f"duplicate package names: {details}")

    for pkg in buildable.packages:
        if pkg.is_local():
            entries = index.find(pkg.name)
            if not entries:
                return BuildResult.fatal(
                    f"package {pkg.name!r} is not present in tmp/.packageinfo"
                )
            if len(entries) > 1:
                return BuildResult.fatal(
                    f"package {pkg.name!r} is ambiguous: "
                    + ", ".join(entry.source_makefile for entry in entries)
                )
            entry = entries[0]
            expected = pkg.expected_source()
            if entry.source_makefile != expected:
                hint = ""
                if pkg.is_local_override():
                    hint = (
                        " (local override must be installed from the "
                        f"{LOCAL_FEED} feed)"
                    )
                return BuildResult.fatal(
                    f"package {pkg.name!r} resolved to {entry.source_makefile}, "
                    f"expected {expected}{hint}"
                )
        else:
            try:
                entry = index.select(
                    pkg.name,
                    feed=pkg.feed if pkg.kind == "feed" else None,
                )
            except PackageLookupError as exc:
                if pkg.kind == "feed":
                    entries = index.find(pkg.name)
                    if entries:
                        return BuildResult.fatal(
                            f"package {pkg.name!r} resolved to "
                            f"{entries[0].source_makefile}, not to feed "
                            f"{pkg.feed!r}"
                        )
                return BuildResult.fatal(
                    f"package {pkg.name!r}: {exc}"
                )
            if pkg.kind == "feed":
                if entry.feed != pkg.feed:
                    return BuildResult.fatal(
                        f"package {pkg.name!r} resolved to "
                        f"{entry.source_makefile}, not to feed {pkg.feed!r}"
                    )
            elif entry.feed is not None:
                log.info(
                    "package %s is provided by feed %s", pkg.name, entry.feed
                )
            if entry.name != pkg.name:
                log.info(
                    "package %s is virtual; resolved to %s",
                    pkg.name,
                    entry.name,
                )

        log.info("package %s -> %s", pkg.name, entry.source_makefile)

    return BuildResult.success()
