import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from lib.build import (
    BUILD_FAIL_RECOVERABLE,
    BUILD_FATAL,
    BUILD_SUCCESS,
    BuildCtx,
    BuildPlanStep,
    BuildPlanTarget,
    BuildResult,
    BuildTarget,
    Step,
    build_step,
)
from lib.executor import callBuildTarget, execute, execute_steps, main
from lib.package import Package


class PartialFailurePackage(Package):
    def __init__(self):
        super().__init__("partial")
        self.buildtarget = [BuildTarget("全部", ["坏", "好"])]

    @build_step("坏")
    def _bad(self):
        raise RuntimeError("boom")

    @build_step("好")
    def _good(self):
        return [Step("good", lambda ctx: BuildResult.success())]


class DummyBuildable:
    def __init__(self, steps, targets=("测试",)):
        self.steps = steps
        self.buildtarget = [
            BuildTarget(name, ["步骤"]) for name in targets
        ]

    def default_buildtarget(self):
        return self.buildtarget[-1]

    def getBuildTarget(self, name):
        for target in self.buildtarget:
            if target.target_name == name:
                return target
        raise ValueError(f"unknown build target {name!r}")

    def getSteps(self, names):
        known = {"步骤"} | {target.target_name for target in self.buildtarget}
        for name in names:
            if name not in known:
                raise ValueError(f"unknown step or target {name!r}")
        return self.steps

    def getBuildPlan(self, names):
        return [
            BuildPlanTarget(
                names[0],
                [BuildPlanStep("步骤", self.steps)],
            )
        ]


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.workspace = os.path.join(self.tmp, "work")

    def test_scope_creates_directory_and_switches_ctx(self):
        seen = {}

        def run(ctx):
            seen["dir"] = ctx.getBuildDir()
            seen["exists"] = os.path.isdir(ctx.getBuildDir())
            return BuildResult.success()

        step = Step(
            "scoped",
            run,
            scope=lambda ctx: os.path.join(ctx.getBuildDir(), "pkg"),
        )
        ctx = BuildCtx(self.workspace)
        result = execute_steps([step], ctx)
        self.assertEqual(result.result, BUILD_SUCCESS, result.fail_msg)
        self.assertEqual(
            seen["dir"], os.path.join(os.path.abspath(self.workspace), "src", "pkg")
        )
        self.assertTrue(seen["exists"])
        self.assertEqual(ctx.getBuildDir(), os.path.join(os.path.abspath(self.workspace), "src"))

    def test_children_run_in_scope(self):
        seen = {}

        def run(ctx):
            seen["dir"] = ctx.getBuildDir()
            return BuildResult.success()

        group = Step(
            "group",
            scope=lambda ctx: os.path.join(ctx.getBuildDir(), "nested"),
            children=(Step("child", run),),
        )
        result = execute_steps([group], BuildCtx(self.workspace))
        self.assertEqual(result.result, BUILD_SUCCESS)
        self.assertTrue(seen["dir"].endswith(os.path.join("src", "nested")))

    def test_recoverable_is_retried(self):
        calls = {"n": 0}

        def run(ctx):
            calls["n"] += 1
            if calls["n"] < 3:
                return BuildResult.recoverable("try again")
            return BuildResult.success()

        result = execute_steps(
            [Step("flaky", run)], BuildCtx(self.workspace, retries=3)
        )
        self.assertEqual(result.result, BUILD_SUCCESS)
        self.assertEqual(calls["n"], 3)

    def test_recoverable_exhausts(self):
        result = execute_steps(
            [Step("bad", lambda ctx: BuildResult.recoverable("no"))],
            BuildCtx(self.workspace, retries=1),
        )
        self.assertEqual(result.result, BUILD_FAIL_RECOVERABLE)

    def test_fatal_stops(self):
        calls = []

        def fatal(ctx):
            calls.append("fatal")
            return BuildResult.fatal("stop")

        def later(ctx):
            calls.append("later")
            return BuildResult.success()

        result = execute_steps(
            [Step("fatal", fatal), Step("later", later)], BuildCtx(self.workspace)
        )
        self.assertEqual(result.result, BUILD_FATAL)
        self.assertEqual(calls, ["fatal"])

    def test_dry_run_has_no_side_effects(self):
        calls = []

        def run(ctx):
            calls.append(ctx.getBuildDir())
            return BuildResult.success()

        step = Step(
            "scoped",
            run,
            scope=lambda ctx: os.path.join(ctx.getBuildDir(), "pkg"),
        )
        ctx = BuildCtx(self.workspace, dry_run=True)
        output = io.StringIO()
        with redirect_stdout(output):
            result = execute_steps([step], ctx)
        self.assertEqual(result.result, BUILD_SUCCESS)
        self.assertEqual(calls, [])
        self.assertFalse(os.path.exists(self.workspace))
        self.assertIn("would scoped", output.getvalue())

    def test_dry_run_marks_failing_step_and_continues(self):
        package = PartialFailurePackage()
        output = io.StringIO()
        errors = io.StringIO()
        with mock.patch(
            "lib.executor._color_enabled", return_value=True
        ), redirect_stdout(output), redirect_stderr(errors):
            code = execute(
                package, BuildCtx(self.workspace, dry_run=True)
            )
        self.assertEqual(code, BUILD_SUCCESS)
        text = output.getvalue()
        self.assertIn("error:", text)
        self.assertIn("坏", text)
        self.assertIn("good", text)
        self.assertIn("\x1b[1;31m", text)
        self.assertNotIn("failed:", errors.getvalue())

    def test_execute_returns_result_code(self):
        buildable = DummyBuildable([Step("ok", lambda ctx: BuildResult.success())])
        self.assertEqual(execute(buildable, BuildCtx(self.workspace)), 0)

        buildable = DummyBuildable([Step("bad", lambda ctx: BuildResult.fatal("x"))])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(execute(buildable, BuildCtx(self.workspace)), 3)

    def test_default_target_is_the_last_one(self):
        buildable = DummyBuildable(
            [Step("ok", lambda ctx: BuildResult.success())],
            targets=("甲", "乙"),
        )
        output = io.StringIO()
        with redirect_stdout(output):
            code = execute(buildable, BuildCtx(self.workspace))
        self.assertEqual(code, 0)
        self.assertIn("done: 乙", output.getvalue())

    def test_execute_selects_explicit_target(self):
        buildable = DummyBuildable(
            [Step("ok", lambda ctx: BuildResult.success())],
            targets=("甲", "乙"),
        )
        output = io.StringIO()
        with redirect_stdout(output):
            code = execute(buildable, BuildCtx(self.workspace), "甲")
        self.assertEqual(code, 0)
        self.assertIn("done: 甲", output.getvalue())

    def test_unknown_explicit_target_is_fatal(self):
        buildable = DummyBuildable(
            [Step("ok", lambda ctx: BuildResult.success())]
        )
        error = io.StringIO()
        with redirect_stderr(error):
            code = execute(buildable, BuildCtx(self.workspace), "不存在")
        self.assertEqual(code, BUILD_FATAL)
        self.assertIn("unknown build target", error.getvalue())

    def test_call_build_target_cli_selects_target(self):
        buildable = DummyBuildable(
            [Step("ok", lambda ctx: BuildResult.success())],
            targets=("甲", "乙"),
        )
        output = io.StringIO()
        with redirect_stdout(output):
            code = callBuildTarget(
                buildable,
                argv=[
                    "--target",
                    "甲",
                    "--dry-run",
                    "--build-dir",
                    self.workspace,
                ],
            )
        self.assertEqual(code, 0)
        self.assertIn("target 甲", output.getvalue())
        self.assertFalse(os.path.exists(self.workspace))

    def test_main_dry_run(self):
        buildable = DummyBuildable([Step("ok", lambda ctx: BuildResult.success())])
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(buildable, ["--dry-run", "--build-dir", self.workspace])
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(self.workspace))
        self.assertIn("dry-run", output.getvalue())
        self.assertIn("target 测试", output.getvalue())


if __name__ == "__main__":
    unittest.main()
