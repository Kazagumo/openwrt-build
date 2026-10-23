import os
import tempfile
import unittest

from lib.build import (
    BUILD_FAIL_RECOVERABLE,
    BUILD_FATAL,
    BUILD_SUCCESS,
    BuildCtx,
    BuildResult,
    Step,
)


class BuildResultTests(unittest.TestCase):
    def test_defaults(self):
        result = BuildResult()
        self.assertEqual(result.result, BUILD_SUCCESS)
        self.assertEqual(result.fail_msg, "")
        self.assertIsNone(result.retry_step)

    def test_helpers(self):
        self.assertEqual(BuildResult.success().result, BUILD_SUCCESS)
        self.assertEqual(
            BuildResult.recoverable("x").result, BUILD_FAIL_RECOVERABLE
        )
        self.assertEqual(BuildResult.fatal("x").result, BUILD_FATAL)
        self.assertIn("x", BuildResult.fatal("x").fail_msg)


class StepTests(unittest.TestCase):
    def test_requires_action_or_children(self):
        with self.assertRaises(ValueError):
            Step("empty")
        with self.assertRaises(ValueError):
            Step("", lambda ctx: BuildResult.success())

    def test_call(self):
        step = Step("ok", lambda ctx: BuildResult.success())
        ctx = BuildCtx(tempfile.mkdtemp())
        self.assertEqual(step(ctx).result, BUILD_SUCCESS)

    def test_group_step_is_not_callable(self):
        child = Step("child", lambda ctx: BuildResult.success())
        group = Step("group", children=(child,))
        with self.assertRaises(RuntimeError):
            group(BuildCtx(tempfile.mkdtemp()))


class BuildCtxTests(unittest.TestCase):
    def test_default_build_dir(self):
        workspace = tempfile.mkdtemp()
        ctx = BuildCtx(workspace)
        self.assertEqual(ctx.getWorkspace(), os.path.abspath(workspace))
        self.assertEqual(
            ctx.getBuildDir(), os.path.join(os.path.abspath(workspace), "src")
        )

    def test_scoped_relative_and_absolute(self):
        workspace = tempfile.mkdtemp()
        ctx = BuildCtx(workspace)
        scoped = ctx.scoped("openwrt")
        self.assertEqual(
            scoped.getBuildDir(),
            os.path.join(os.path.abspath(workspace), "src", "openwrt"),
        )
        self.assertEqual(scoped.getWorkspace(), ctx.getWorkspace())
        self.assertFalse(scoped.dry_run)

        absolute = ctx.scoped(os.path.join(workspace, "elsewhere"))
        self.assertEqual(absolute.getBuildDir(), os.path.join(workspace, "elsewhere"))
        self.assertEqual(ctx.getBuildDir().endswith(os.path.join("src")), True)

    def test_scoped_inherits_options(self):
        ctx = BuildCtx(tempfile.mkdtemp(), dry_run=True, retries=1)
        child = ctx.scoped("x")
        self.assertTrue(child.dry_run)
        self.assertEqual(child.retries, 1)

    def test_invalid_options(self):
        with self.assertRaises(ValueError):
            BuildCtx("")
        with self.assertRaises(ValueError):
            BuildCtx(tempfile.mkdtemp(), retries=-1)
        with self.assertRaises(ValueError):
            BuildCtx(tempfile.mkdtemp()).scoped("")


if __name__ == "__main__":
    unittest.main()
