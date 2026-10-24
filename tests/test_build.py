import os
import tempfile
import unittest

from lib.build import (
    BUILD_FAIL_RECOVERABLE,
    BUILD_FATAL,
    BUILD_SUCCESS,
    BuildCtx,
    BuildResult,
    BuildTarget,
    ConditionalSteps,
    Step,
    build_step,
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


class BuildTargetTests(unittest.TestCase):
    def test_stores_names_and_copies_steps(self):
        steps = ["第一步", ConditionalSteps(["第二步"], when=False)]
        target = BuildTarget("准备", steps)
        self.assertEqual(target.target_name, "准备")
        self.assertEqual(len(target.target_steps), 2)
        steps.append("第三步")
        self.assertEqual(len(target.target_steps), 2)

    def test_rejects_invalid_targets(self):
        with self.assertRaises(ValueError):
            BuildTarget("", ["步骤"])
        with self.assertRaises(ValueError):
            BuildTarget("目标", [])
        with self.assertRaises(ValueError):
            BuildTarget("目标", "步骤")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            BuildTarget("目标", [""])
        with self.assertRaises(ValueError):
            BuildTarget("目标", [42])  # type: ignore[list-item]


class ConditionalStepsTests(unittest.TestCase):
    def test_true_and_false(self):
        enabled = ConditionalSteps(["a", "b"], when=True)
        disabled = ConditionalSteps(["a", "b"], when=False)
        self.assertTrue(enabled.is_enabled())
        self.assertFalse(disabled.is_enabled())

    def test_callable_is_evaluated_once_per_call(self):
        calls = {"n": 0}

        def when() -> bool:
            calls["n"] += 1
            return True

        group = ConditionalSteps(["a"], when=when)
        self.assertTrue(group.is_enabled())
        self.assertTrue(group.is_enabled())
        self.assertEqual(calls["n"], 2)

    def test_rejects_invalid_definition(self):
        with self.assertRaises(ValueError):
            ConditionalSteps([])
        with self.assertRaises(ValueError):
            ConditionalSteps("a")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ConditionalSteps([""])
        with self.assertRaises(ValueError):
            ConditionalSteps(["a"], when="yes")  # type: ignore[arg-type]

    def test_requires_bool_result(self):
        group = ConditionalSteps(["a"], when=lambda: 1)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            group.is_enabled()

    def test_wraps_condition_exceptions(self):
        def when() -> bool:
            raise RuntimeError("boom")

        group = ConditionalSteps(["a"], when=when)
        with self.assertRaises(ValueError):
            group.is_enabled()


class BuildStepDecoratorTests(unittest.TestCase):
    def test_records_name(self):
        @build_step("准备")
        def action() -> None:
            pass

        self.assertEqual(action.__build_step_name__, "准备")

    def test_rejects_empty_name(self):
        with self.assertRaises(ValueError):
            build_step("")

    def test_rejects_non_callable(self):
        with self.assertRaises(TypeError):
            build_step("步骤")("not callable")  # type: ignore[arg-type]

    def test_rejects_conflicting_decorators(self):
        with self.assertRaises(ValueError):
            @build_step("新名字")
            @build_step("旧名字")
            def action() -> None:
                pass


if __name__ == "__main__":
    unittest.main()
