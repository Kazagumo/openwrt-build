import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout

from lib.build import (
    BUILD_FAIL_RECOVERABLE,
    BUILD_FATAL,
    BUILD_SUCCESS,
    BuildCtx,
    BuildResult,
    Step,
)
from lib.executor import execute, execute_steps, main


class DummyBuildable:
    def __init__(self, steps):
        self.steps = steps

    def getActions(self):
        return self.steps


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

    def test_execute_returns_result_code(self):
        buildable = DummyBuildable([Step("ok", lambda ctx: BuildResult.success())])
        self.assertEqual(execute(buildable, BuildCtx(self.workspace)), 0)

        buildable = DummyBuildable([Step("bad", lambda ctx: BuildResult.fatal("x"))])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(execute(buildable, BuildCtx(self.workspace)), 3)

    def test_main_dry_run(self):
        buildable = DummyBuildable([Step("ok", lambda ctx: BuildResult.success())])
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(buildable, ["--dry-run", "--build-dir", self.workspace])
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(self.workspace))
        self.assertIn("dry-run", output.getvalue())


if __name__ == "__main__":
    unittest.main()
