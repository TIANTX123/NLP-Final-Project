"""Host-side failure/concurrency tests; real isolation checks are in Docker integration."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

from contracts import ToolRequest
from local_tools import DockerRunner, FileLocalTools
from local_tools.docker_runner import Execution, SandboxUnavailable, _communicate_bounded
from local_tools.workspace import CommandResult


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.runner = DockerRunner()
        self.local = FileLocalTools(Path(self.temp.name) / "runtime", ("writer", "researcher"), runner=self.runner)
        self.workspace = self.local.workspace_for("writer")
        self.workspace.write_file("main.py", b"print('hello')\n")
        self.workspace.write_file("input.txt", b"source")

    def request(self, tool="run_script", arguments=None, agent="writer"):
        return ToolRequest("task", "step", uuid4().hex, agent, tool,
                           arguments or {"script": "main.py", "path": "input.txt", "mode": "cli"})

    def test_invalid_execution_modes_and_paths_do_not_start_docker(self):
        cases = [
            {"script": "main.py", "path": "input.txt", "mode": "shell"},
            {"script": "main.py", "path": "input.txt", "output": "../escape.txt"},
            {"script": "main.py", "path": "input.txt", "output": "input.txt"},
            {"script": "missing.py", "path": "input.txt"},
            {"script": "input.txt", "path": "input.txt"},
        ]
        with patch.object(self.runner, "run") as run:
            for args in cases:
                self.assertIn(self.local.execute(self.request(arguments=args)).status, {"failed", "denied"})
            run.assert_not_called()

    def test_direct_command_rejects_shell_git_inline_python_and_invalid_timeout(self):
        for argv in (("sh", "main.py"), ("git", "push"), ("python", "-c", "print(1)"),
                     ("python", "../main.py"), ("python", "main.py", "bad\x00")):
            with self.subTest(argv=argv), self.assertRaises((ValueError, PermissionError)):
                self.workspace.run_command(argv, 1)
        with patch.object(self.runner, "_resolve_image") as resolve:
            for timeout in (0, -1, True, float("nan"), float("inf"), 1000):
                with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                    self.workspace.run_command(("python", "main.py"), timeout)
            resolve.assert_not_called()

    def test_missing_docker_returns_explicit_failure_without_fallback(self):
        with patch("local_tools.docker_runner.subprocess.run", side_effect=FileNotFoundError("docker")):
            result = self.local.execute(self.request())
        self.assertEqual(result.status, "failed", result)
        self.assertIn("Docker", result.error)
        self.assertFalse(result.artifacts)

    def test_output_conflict_preserves_newer_file(self):
        self.workspace.write_file("output.txt", b"old")

        def execute(*args, **kwargs):
            self.workspace.write_file("output.txt", b"newer concurrent work")
            return Execution(CommandResult(0, "", "", False), {"output.txt": b"script output"})

        with patch.object(self.runner, "run", side_effect=execute):
            result = self.local.execute(self.request())
        self.assertEqual(result.status, "failed", result)
        self.assertIn("已被其他操作修改", result.error)
        read = self.local.execute(self.request("read_file", {"path": "output.txt"}))
        self.assertEqual(read.data["text"], "newer concurrent work")

    def test_other_agents_can_work_during_container_execution(self):
        started, release = threading.Event(), threading.Event()

        def execute(*args, **kwargs):
            started.set()
            if not release.wait(5):
                raise AssertionError("execution test did not release")
            return Execution(CommandResult(0, "", "", False), {"output.txt": b"result"})

        with patch.object(self.runner, "run", side_effect=execute), ThreadPoolExecutor(2) as pool:
            running = pool.submit(self.local.execute, self.request())
            self.assertTrue(started.wait(2))
            try:
                writing = pool.submit(self.local.execute, self.request(
                    "create_file", {"path": "parallel.txt", "text": "parallel"}, "researcher"))
                self.assertEqual(writing.result(timeout=2).status, "succeeded")
            finally:
                release.set()
            self.assertEqual(running.result(timeout=2).status, "succeeded")

    def test_success_without_expected_output_is_failure(self):
        with patch.object(self.runner, "run", return_value=Execution(CommandResult(0, "", "", False))):
            result = self.local.execute(self.request())
        self.assertEqual(result.status, "failed")
        self.assertFalse(result.artifacts)

    def test_success_without_real_test_metadata_is_failure(self):
        with patch.object(self.runner, "run", return_value=Execution(CommandResult(0, "", "", False))):
            result = self.local.execute(self.request("test_script", {"script": "main.py", "path": "input.txt"}))
        self.assertEqual(result.status, "failed")
        self.assertIn("真实通过", result.error)

    def test_container_cleanup_failure_keeps_operation_unknown(self):
        self.runner._image_id = "sha256:" + "a" * 64
        with patch("local_tools.docker_runner._communicate_bounded", return_value=(0, b"{}", b"", False, False)), \
             patch("local_tools.docker_runner.subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "daemon unavailable")):
            request = self.request()
            result = self.local.execute(request)
        self.assertEqual(result.status, "unknown")
        self.assertEqual(self.local.execute(request).status, "unknown")

    @unittest.skipIf(os.name == "nt", "POSIX symlink fixture; Windows junction checked in test_runtime")
    def test_snapshot_rejects_links_before_container_execution(self):
        directory = self.workspace._directory / self.workspace._key
        try:
            (directory / "escape.txt").symlink_to(Path(self.temp.name) / "outside")
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                self.skipTest("Windows用户没有创建符号链接的权限。")
            raise
        with patch.object(self.runner, "run") as run:
            result = self.local.execute(self.request())
            run.assert_not_called()
        self.assertEqual(result.status, "denied")

    def test_host_protocol_capture_enforces_byte_limit(self):
        code, out, err, timed_out, overflow = _communicate_bounded(
            [sys.executable, "-c", "import sys; sys.stdout.write('x' * 1000000)"], b"", 2, 1024)
        self.assertTrue(overflow)
        self.assertFalse(timed_out)
        self.assertLessEqual(len(out), 1024)

    def test_host_protocol_capture_enforces_timeout(self):
        _, _, _, timed_out, overflow = _communicate_bounded(
            [sys.executable, "-c", "import time; time.sleep(10)"], b"", .1, 1024)
        self.assertTrue(timed_out)
        self.assertFalse(overflow)

    def test_script_tools_only_advertised_when_backend_configured(self):
        self.assertIn("run_script", {tool.name for tool in self.local.list_tools()})
        disabled = FileLocalTools(Path(self.temp.name) / "disabled", ("writer",))
        self.assertNotIn("run_script", {tool.name for tool in disabled.list_tools()})
        self.assertEqual(disabled.execute(self.request()).status, "failed")


if __name__ == "__main__":
    unittest.main()
