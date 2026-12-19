"""Opt-in REAL Docker checks: NLP_C_DOCKER_TESTS=1 python -m unittest discover ..."""

import json
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from contracts import AgentOutcome, Subtask, ToolRecord, ToolRequest
from local_tools import DockerRunner, FileLocalTools, PersistentMemory


CLEANER = 'def clean(text):\n    return "\\n".join(line.strip().lower() for line in text.splitlines() if line.strip()) + "\\n"\n'


@unittest.skipUnless(os.environ.get("NLP_C_DOCKER_TESTS") == "1", "opt-in real Docker integration")
class DockerIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = DockerRunner(timeout_seconds=2, max_timeout_seconds=5)
        cls.runner._resolve_image()  # With opt-in, missing Docker/image is a failure, not a skip.
        cls.before = cls.containers()

    @staticmethod
    def containers():
        result = subprocess.run(["docker", "ps", "-aq", "--filter", "label=nlp.c.sandbox=true"],
                                capture_output=True, text=True, check=True, timeout=10)
        return set(result.stdout.split())

    @classmethod
    def tearDownClass(cls):
        remaining = cls.containers() - cls.before
        if remaining:
            raise AssertionError(f"Sandbox containers leaked: {remaining}")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "runtime"
        self.local = FileLocalTools(self.root, ("writer", "researcher"), runner=self.runner)
        self.write("input.txt", " ALPHA \n\n BETA\n")

    def request(self, name, arguments, action=None):
        return ToolRequest("task", "step", action or uuid4().hex, "writer", name, arguments)

    def call(self, name, arguments):
        return self.local.execute(self.request(name, arguments))

    def write(self, path, text):
        return self.local.workspace_for("writer").write_file(path, text.encode())

    def test_cleaning_runs_real_code_and_detects_bad_implementation(self):
        self.write("clean.py", "def clean(text): return text\n")
        bad = self.call("test_script", {"script": "clean.py", "path": "input.txt"})
        self.assertEqual(bad.status, "failed", bad)
        self.assertGreater(bad.data["tests_failed"], 0)
        self.assertEqual(bad.data["fix"], "inspect_format")
        self.write("clean.py", CLEANER)
        good = self.call("test_script", {"script": "clean.py", "path": "input.txt"})
        self.assertEqual(good.status, "succeeded", good)
        self.assertEqual(good.data["tests_passed"], 4)
        output = self.call("run_script", {"script": "clean.py", "path": "input.txt"})
        self.assertEqual(output.status, "succeeded", output)
        self.assertEqual(self.local.workspace_for("writer").read_artifact(output.artifacts[0].artifact_id), b"alpha\nbeta\n")

    def test_cli_supports_local_imports_and_exports_only_selected_file(self):
        self.write("helper.py", "def transform(text): return text.upper()\n")
        self.write("main.py", "from pathlib import Path\nimport sys\nfrom helper import transform\n"
                   "text = Path(sys.argv[1]).read_text()\nPath(sys.argv[1]).write_text('changed in container')\n"
                   "Path('unselected.txt').write_text('not exported')\n"
                   "Path(sys.argv[2]).write_text(transform(text))\nprint('CLI worked')\n")
        result = self.call("run_script", {"script": "main.py", "path": "input.txt", "mode": "cli", "output": "result.txt"})
        self.assertEqual(result.status, "succeeded", result)
        self.assertIn("CLI worked", result.data["stdout"])
        self.assertEqual(self.call("read_file", {"path": "input.txt"}).data["text"], " ALPHA \n\n BETA\n")
        self.assertEqual(self.call("read_file", {"path": "unselected.txt"}).status, "failed")

    def test_task_scoped_html_generation_uses_history_and_local_imports(self):
        for i in range(130):
            self.write(f"tasks/t1/archive/{i}.txt", "old")
        for i in range(5):
            self.write(f"tasks/t1/large{i}.txt", "x" * (2 * 1024 * 1024))
        self.write("tasks/t1/source.txt", "芯片")
        self.write("tasks/t2/helper.py", "def render(text): return '<h1>' + text + '</h1>'\n")
        self.write("tasks/t2/main.py", "from helper import render\ndef clean(text): return render(text)\n")
        self.write("tasks/t2/test_main.py", "import unittest\nfrom main import clean\n"
                   "class Tests(unittest.TestCase):\n def test_html(self): self.assertEqual(clean('芯片'), '<h1>芯片</h1>')\n")
        arguments = {"script": "tasks/t2/main.py", "path": "tasks/t1/source.txt"}
        tested = self.call("test_script", {**arguments, "test_file": "tasks/t2/test_main.py"})
        self.assertEqual(tested.status, "succeeded", tested)
        self.assertEqual(tested.data["tests_passed"], 1)
        result = self.call("run_script", {**arguments, "output": "tasks/t2/slides.html"})
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(result.artifacts[0].media_type, "text/html")
        self.assertEqual(self.call("read_file", {"path": "tasks/t2/slides.html"}).data["text"], "<h1>芯片</h1>")

    def test_explicit_snapshot_excludes_other_files_in_real_container(self):
        self.write("main.py", "from pathlib import Path\nimport sys\n"
                   "assert not Path('private.txt').exists()\n"
                   "Path(sys.argv[2]).write_text('<h1>'+Path(sys.argv[1]).read_text()+'</h1>')\n")
        self.write("private.txt", "must not be copied")
        result = self.call("run_script", {"script": "main.py", "path": "input.txt", "files": [],
                                          "mode": "cli", "output": "result.html"})
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(result.artifacts[0].media_type, "text/html")
        self.assertEqual(self.call("read_file", {"path": "private.txt"}).data["text"], "must not be copied")

    def test_custom_unittest_success_failure_empty_and_skipped(self):
        self.write("maths.py", "def add(a, b): return a + b\n")
        arguments = {"script": "maths.py", "path": "input.txt", "test_file": "test_maths.py"}
        cases = [
            ("import unittest\nfrom maths import add\nclass Tests(unittest.TestCase):\n def test_add(self): self.assertEqual(add(2, 3), 5)\n", "succeeded"),
            ("import unittest\nfrom maths import add\nclass Tests(unittest.TestCase):\n def test_add(self): self.assertEqual(add(2, 3), 9)\n", "failed"),
            ("# no tests\n", "failed"),
            ("import unittest\nclass Tests(unittest.TestCase):\n @unittest.skip('skip')\n def test_skip(self): pass\n", "failed"),
        ]
        for source, status in cases:
            with self.subTest(status=status, source=source):
                self.write("test_maths.py", source)
                result = self.call("test_script", arguments)
                self.assertEqual(result.status, status, result)

    def test_generic_command_preserves_exit_code_stdout_and_stderr(self):
        self.write("exit.py", "import sys\nprint('hello')\nprint('problem', file=sys.stderr)\nsys.exit(7)\n")
        result = self.local.workspace_for("writer").run_command(("python3", "exit.py"), 2)
        self.assertEqual(result.exit_code, 7, result)
        self.assertIn("hello", result.stdout)
        self.assertIn("problem", result.stderr)
        self.assertFalse(result.timed_out)

    def test_timeout_cleans_up_detached_child(self):
        self.write("loop.py", "import subprocess,sys,time\n"
                   "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(90)'], start_new_session=True)\n"
                   "print('started', flush=True)\ntime.sleep(90)\n")
        result = self.local.workspace_for("writer").run_command(("python", "loop.py"), 0.3)
        self.assertTrue(result.timed_out, result)
        self.assertIn("started", result.stdout)

    def test_host_files_environment_network_and_privileges_are_isolated(self):
        sentinel = Path(self.temp.name) / "host-secret.txt"
        sentinel.write_text("secret")
        self.local.workspace_for("researcher").write_file("secret.txt", b"another agent")
        script = f'''import json,os,pathlib,socket
root_write = True
try:
 pathlib.Path('/etc/c-should-not-exist').write_text('bad')
except OSError:
 root_write = False
network = True
try:
 socket.create_connection(('1.1.1.1', 53), timeout=.3).close()
except OSError:
 network = False
print(json.dumps(dict(uid=os.getuid(), host_visible=pathlib.Path({str(sentinel)!r}).exists(),
 other_visible=pathlib.Path('/workspace/secret.txt').exists(),
 database_visible=pathlib.Path('/workspace/state.sqlite3').exists(),
 socket_visible=pathlib.Path('/var/run/docker.sock').exists(),
 secret=os.environ.get('NLP_C_HOST_SECRET'), root_write=root_write, network=network,
 memory=pathlib.Path('/sys/fs/cgroup/memory.max').read_text().strip(),
 pids=pathlib.Path('/sys/fs/cgroup/pids.max').read_text().strip())))
'''
        self.write("probe.py", script)
        with patch.dict(os.environ, {"NLP_C_HOST_SECRET": "must-not-leak"}):
            result = self.local.workspace_for("writer").run_command(("python", "probe.py"), 2)
        self.assertEqual(result.exit_code, 0, result)
        data = json.loads(result.stdout)
        self.assertNotEqual(data["uid"], 0)
        for key in ("host_visible", "other_visible", "database_visible", "socket_visible", "root_write", "network"):
            self.assertFalse(data[key], (key, data))
        self.assertIsNone(data["secret"])
        self.assertEqual(data["memory"], "268435456")
        self.assertEqual(data["pids"], "64")

    def test_symlink_and_hardlink_outputs_are_not_exported(self):
        for statement in ("os.symlink('/etc/hostname', sys.argv[2])",
                          "os.link(sys.argv[1], sys.argv[2])"):
            with self.subTest(statement=statement):
                self.write("links.py", "import os,sys\n" + statement + "\n")
                result = self.call("run_script", {"script": "links.py", "path": "input.txt", "mode": "cli"})
                self.assertEqual(result.status, "failed", result)
                self.assertFalse(result.artifacts)
                self.assertEqual(self.call("read_file", {"path": "output.txt"}).status, "failed")

    def test_output_parent_symlink_is_not_exported(self):
        self.write("links.py", "import os,sys,pathlib\nos.symlink('/tmp', 'escape')\npathlib.Path(sys.argv[2]).write_text('bad')\n")
        result = self.call("run_script", {"script": "links.py", "path": "input.txt", "mode": "cli", "output": "escape/output.txt"})
        self.assertEqual(result.status, "failed", result)
        self.assertFalse(result.artifacts)

    def test_oversized_output_is_not_imported(self):
        small = FileLocalTools(self.root, ("writer",), runner=self.runner, max_file_bytes=1024)
        self.write("large.py", "import pathlib,sys\npathlib.Path(sys.argv[2]).write_text('x'*4096)\n")
        result = small.execute(self.request("run_script", {"script": "large.py", "path": "input.txt", "mode": "cli"}))
        self.assertEqual(result.status, "failed", result)
        self.assertFalse(result.artifacts)

    def test_large_logs_are_truncated_without_host_memory_growth(self):
        self.write("logs.py", "print('x' * 1000000)\n")
        result = self.local.workspace_for("writer").run_command(("python", "logs.py"), 2)
        self.assertEqual(result.exit_code, 0, result)
        self.assertLess(len(result.stdout), 66000)
        self.assertIn("output truncated", result.stdout)

    def test_failed_script_does_not_deliver_partial_output(self):
        self.write("bad.py", "import pathlib,sys\npathlib.Path(sys.argv[2]).write_text('partial')\nsys.exit(3)\n")
        result = self.call("run_script", {"script": "bad.py", "path": "input.txt", "mode": "cli"})
        self.assertEqual(result.status, "failed", result)
        self.assertEqual(result.data["exit_code"], 3)
        self.assertFalse(result.artifacts)
        self.assertEqual(self.call("read_file", {"path": "output.txt"}).status, "failed")

    def test_completed_script_action_is_not_reexecuted(self):
        self.write("clean.py", CLEANER)
        request = self.request("run_script", {"script": "clean.py", "path": "input.txt"})
        with patch.object(self.runner, "run", wraps=self.runner.run) as run:
            first = self.local.execute(request)
            second = self.local.execute(request)
        self.assertEqual(first.status, "succeeded", first)
        self.assertEqual(first, second)
        self.assertEqual(run.call_count, 1)

    def test_memory_learns_from_real_fail_repair_pass_and_survives_restart(self):
        records = []

        def execute(name, args, task="task", step="step"):
            request = ToolRequest(task, step, uuid4().hex, "writer", name, args)
            started = datetime.now(timezone.utc)
            result = self.local.execute(request)
            records.append(ToolRecord(request, result, started, datetime.now(timezone.utc)))
            return result

        self.write("clean.py", "def clean(text): return text\n")
        args = {"script": "clean.py", "path": "input.txt"}
        failed = execute("test_script", args)
        self.assertEqual(failed.status, "failed", failed)
        self.assertGreater(failed.data["tests_failed"], 0)
        self.assertEqual(execute("inspect_input", {"path": "input.txt"}).status, "succeeded")
        self.assertEqual(execute("update_file", {"path": "clean.py", "text": CLEANER}).status, "succeeded")
        self.assertEqual(execute("test_script", args).status, "succeeded")
        output = execute("run_script", args)
        self.assertEqual(output.status, "succeeded", output)
        step = Subtask("step", "task", None, "user", "writer", "清洗文本", (), "completed")
        outcome = AgentOutcome("task", "writer", "清洗文本", "completed", (step,), tuple(records), (), "完成", None)
        memory = PersistentMemory(self.root, ("writer", "researcher"))
        self.assertTrue(memory.learn(outcome).changed_memory_ids)
        restarted = PersistentMemory(self.root, ("writer", "researcher"))
        recalled = restarted.recall("writer", "清洗另一份文本")
        self.assertIn("先检查输入格式", recalled[0].lesson)
        self.assertFalse(restarted.recall("researcher", "清洗文本"))
        self.write("second/input.txt", " BETA \n\n GAMMA\n")
        # A deterministic consumer demonstrates use of recalled context; the real
        # B model remains a separate integration responsibility.
        self.assertEqual(execute("inspect_input", {"path": "second/input.txt"}, "task-2", "step-2").status, "succeeded")
        execute("create_file", {"path": "second/clean.py", "text": CLEANER}, "task-2", "step-2")
        result = execute("test_script", {"script": "second/clean.py", "path": "second/input.txt"}, "task-2", "step-2")
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(result.data["tests_passed"], 4)
        tests = [row for row in records if row.request.task_id == "task-2" and row.request.tool_name == "test_script"]
        self.assertEqual(len(tests), 1)


if __name__ == "__main__":
    unittest.main()
