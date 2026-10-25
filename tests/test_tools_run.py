import subprocess
import unittest
from unittest import mock

from lib.tools import run as run_module
from lib.tools.run import (
    RETURNCODE_MISSING,
    RETURNCODE_TIMEOUT,
    error_detail,
    failure_reason,
    find_program,
    missing_result,
    run,
)


class RunTests(unittest.TestCase):
    def test_returns_process_and_passes_options(self):
        proc = subprocess.CompletedProcess(["git"], 0, "out", "err")
        with mock.patch.object(
            run_module.subprocess, "run", return_value=proc
        ) as run_mock:
            result = run(
                ["git", "status"],
                cwd="/repo",
                timeout=5,
                env={"PATH": "/bin"},
            )
        self.assertIs(result, proc)
        run_mock.assert_called_once_with(
            ["git", "status"],
            cwd="/repo",
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
            env={"PATH": "/bin"},
        )

    def test_forward_stdout_inherits_terminal(self):
        proc = subprocess.CompletedProcess(["make"], 0, None, "")
        with mock.patch.object(
            run_module.subprocess, "run", return_value=proc
        ) as run_mock:
            result = run(["make", "-j", "8"], forward_stdout=True)
        self.assertIs(result, proc)
        kwargs = run_mock.call_args.kwargs
        self.assertIsNone(kwargs["stdout"])
        self.assertEqual(kwargs["stderr"], subprocess.PIPE)
        self.assertNotIn("capture_output", kwargs)

    def test_oserror_becomes_127(self):
        with mock.patch.object(
            run_module.subprocess,
            "run",
            side_effect=OSError("cannot execute"),
        ):
            result = run(["git"])
        self.assertEqual(result.returncode, RETURNCODE_MISSING)
        self.assertEqual(result.stdout, "")
        self.assertIn("cannot execute", result.stderr)

    def test_timeout_becomes_124(self):
        with mock.patch.object(
            run_module.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(["make"], 5),
        ):
            result = run(
                ["make"], timeout=5, operation="make -s defconfig"
            )
        self.assertEqual(result.returncode, RETURNCODE_TIMEOUT)
        self.assertIn("make -s defconfig timed out after 5s", result.stderr)

    def test_timeout_defaults_to_command_line(self):
        with mock.patch.object(
            run_module.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(["sleep"], 1),
        ):
            result = run(["sleep", "10"], timeout=1)
        self.assertIn("sleep 10 timed out after 1s", result.stderr)

    def test_missing_result_is_127(self):
        result = missing_result(["make"], "GNU make is not available")
        self.assertEqual(result.args, ["make"])
        self.assertEqual(result.returncode, RETURNCODE_MISSING)
        self.assertEqual(result.stderr, "GNU make is not available")


class FindProgramTests(unittest.TestCase):
    def test_returns_first_match(self):
        with mock.patch.object(
            run_module.shutil,
            "which",
            side_effect=lambda name: {
                "gmake": "/opt/homebrew/bin/gmake",
                "make": "/usr/bin/make",
            }.get(name),
        ):
            self.assertEqual(
                find_program("gmake", "make"),
                ("gmake", "/opt/homebrew/bin/gmake"),
            )

    def test_missing_program(self):
        with mock.patch.object(run_module.shutil, "which", return_value=None):
            self.assertIsNone(find_program("gmake", "make"))


class FailureReasonTests(unittest.TestCase):
    def test_missing_named_program(self):
        proc = subprocess.CompletedProcess(["git"], 127, "", "not found")
        self.assertEqual(
            failure_reason(proc, program="git"),
            "git is not available (not found)",
        )

    def test_missing_unnamed_program(self):
        proc = subprocess.CompletedProcess(["x"], 127, "", "not found")
        self.assertEqual(
            failure_reason(proc), "executable not available (not found)"
        )

    def test_missing_without_output(self):
        proc = subprocess.CompletedProcess(["x"], 127, "", "")
        self.assertEqual(failure_reason(proc), "executable not available")

    def test_empty_output_uses_status(self):
        proc = subprocess.CompletedProcess(["make"], 2, "", "")
        self.assertEqual(failure_reason(proc), "exit status 2")

    def test_empty_output_names_program(self):
        proc = subprocess.CompletedProcess(["git"], 2, "", "")
        self.assertEqual(
            failure_reason(proc, program="git"), "git exited with status 2"
        )

    def test_prefers_stderr_and_collapses_whitespace(self):
        proc = subprocess.CompletedProcess(
            ["make"], 2, "ignored", "  bad \n config \t here  "
        )
        self.assertEqual(
            failure_reason(proc), "exit status 2: bad config here"
        )

    def test_truncates_long_output(self):
        proc = subprocess.CompletedProcess(["make"], 2, "", "x" * 900)
        reason = failure_reason(proc)
        self.assertTrue(reason.startswith("exit status 2: ..."))
        self.assertTrue(reason.endswith("x" * 797))
        self.assertEqual(len(reason), len("exit status 2: ") + 800)


class ErrorDetailTests(unittest.TestCase):
    def test_missing_executable(self):
        proc = subprocess.CompletedProcess(["make"], 127, "", "not found")
        self.assertEqual(
            error_detail(proc, "make -s defconfig"),
            "make -s defconfig failed: executable not available (not found)",
        )

    def test_empty_output(self):
        proc = subprocess.CompletedProcess(["make"], 2, "", "")
        self.assertEqual(
            error_detail(proc, "make -s defconfig"),
            "make -s defconfig failed: exit status 2",
        )

    def test_prefers_stderr_and_collapses_whitespace(self):
        proc = subprocess.CompletedProcess(
            ["make"], 2, "ignored", "  bad \n config \t here  "
        )
        self.assertEqual(
            error_detail(proc, "make -s defconfig"),
            "make -s defconfig failed: exit status 2: bad config here",
        )

    def test_truncates_long_output(self):
        proc = subprocess.CompletedProcess(["make"], 2, "", "x" * 900)
        detail = error_detail(proc, "make")
        self.assertTrue(detail.endswith("x" * 797))
        self.assertIn("failed: exit status 2: ...", detail)
        self.assertEqual(
            len(detail), len("make failed: exit status 2: ") + 800
        )

    def test_names_program(self):
        proc = subprocess.CompletedProcess(["git"], 128, "", "boom")
        self.assertEqual(
            error_detail(proc, "git fetch", program="git"),
            "git fetch failed: exit status 128: boom",
        )


if __name__ == "__main__":
    unittest.main()
