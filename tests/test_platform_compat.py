"""Portable import/process regressions and native Windows filesystem checks.

Native tests are explicitly skipped outside Windows; their skip is not proof
that Windows has been validated. Run this file on Windows with a local NTFS root.
"""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import inspect
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from uuid import uuid4

from contracts import ToolRequest
from local_tools import create_services, DockerGitRunner
from local_tools._process import communicate_bounded
from local_tools.git_service import GitService
from local_tools.storage import Storage
from local_tools.sandbox import AccessDenied, FileWorkspace, path_parts


ROOT = Path(__file__).resolve().parents[1]


class PlatformContracts(unittest.TestCase):
    def test_protocol_imports_do_not_load_backends(self):
        code = """import sys, importlib.abc
class NoFcntl(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'fcntl': raise ModuleNotFoundError('not available', name=fullname)
sys.meta_path.insert(0, NoFcntl())
from local_tools.memory import MemoryService
from local_tools.workspace import LocalTools, WorkspaceAccess
assert 'local_tools.local_service' not in sys.modules
assert 'local_tools.docker_runner' not in sys.modules
assert 'local_tools.git_service' not in sys.modules
import local_tools
for name in local_tools.__all__:
    first = getattr(local_tools, name)
    assert first is getattr(local_tools, name)
assert 'fcntl' not in sys.modules
assert set(local_tools.__all__) <= set(dir(local_tools))
try: local_tools.not_an_export
except AttributeError: pass
else: raise AssertionError('missing AttributeError')
"""
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_public_parameter_contracts_are_unchanged(self):
        from local_tools.workspace import LocalTools, WorkspaceAccess
        from local_tools.memory import MemoryService
        from local_tools.local_service import FileLocalTools
        from local_tools.memory_service import PersistentMemory
        for protocol, implementation in ((LocalTools, FileLocalTools),
                                         (WorkspaceAccess, FileWorkspace),
                                         (MemoryService, PersistentMemory)):
            for name, method in vars(protocol).items():
                if name.startswith("_") or not inspect.isfunction(method):
                    continue
                with self.subTest(interface=protocol.__name__, method=name):
                    expected = inspect.signature(method).parameters.values()
                    actual = inspect.signature(getattr(implementation, name)).parameters.values()
                    self.assertEqual([(p.name, p.kind, p.default) for p in actual],
                                     [(p.name, p.kind, p.default) for p in expected])

    def test_windows_aliases_and_stream_names_are_rejected(self):
        bad = ["CON.txt", "nul.py", "LPT1.md", "COM¹.txt", "aux /report.md",
               "CONIN$.txt", "folder./a.txt", "folder /a.txt", "a.txt:stream",
               "a?.txt", "a*.txt", "a|b.txt", "a<b.txt", 'a"b.txt']
        for path in bad:
            with self.subTest(path=path), self.assertRaises(AccessDenied):
                path_parts(path)
        self.assertEqual(path_parts("会议/报告.txt"), ("会议", "报告.txt"))

    def test_cross_process_git_lock_exclusion_and_release(self):
        with tempfile.TemporaryDirectory() as root:
            service = GitService(Storage(root), DockerGitRunner())
            code = """import sys,time
from local_tools.git_service import GitService
from local_tools.git_runner import DockerGitRunner
from local_tools.storage import Storage
service=GitService(Storage(sys.argv[1]),DockerGitRunner())
try:
    with service._lock('writer','task',time.monotonic()+.15): print('acquired')
except TimeoutError: print('blocked')
"""
            def child():
                result = subprocess.run([sys.executable, "-B", "-c", code, root], cwd=ROOT,
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout.strip()
            with service._lock("writer", "task", time.monotonic() + 2):
                self.assertEqual(child(), "blocked")
            self.assertEqual(child(), "acquired")


class PortableProcessTests(unittest.TestCase):
    def test_simultaneous_input_stdout_stderr_cannot_deadlock(self):
        payload = b"x" * 600000
        code = "import sys;sys.stdout.buffer.write(b'o'*200000);sys.stdout.flush();sys.stderr.buffer.write(b'e'*200000);sys.stderr.flush();d=sys.stdin.buffer.read();sys.stdout.buffer.write(str(len(d)).encode()+b'\\n')"
        rc, out, err, timed_out, overflow = communicate_bounded(
            [sys.executable, "-c", code], payload, 5, 700000)
        self.assertEqual(rc, 0)
        self.assertFalse(timed_out or overflow)
        self.assertEqual(out, b"o" * 200000 + b"600000\n")
        self.assertEqual(err, b"e" * 200000)

    def test_timeout_while_child_never_reads_stdin(self):
        start = time.monotonic()
        _, _, _, timed_out, overflow = communicate_bounded(
            [sys.executable, "-c", "import time; time.sleep(30)"], b"x" * 2000000, .2, 1024)
        self.assertTrue(timed_out)
        self.assertFalse(overflow)
        self.assertLess(time.monotonic() - start, 5)

    def test_stderr_limit_is_bounded(self):
        _, _, err, timed_out, overflow = communicate_bounded(
            [sys.executable, "-c", "import sys;sys.stderr.buffer.write(b'x'*1000000)"], b"", 5, 1024)
        self.assertTrue(overflow)
        self.assertFalse(timed_out)
        self.assertLessEqual(len(err), 1024)

    def test_early_closed_stdin_and_nonzero_exit(self):
        rc, out, err, timed_out, overflow = communicate_bounded(
            [sys.executable, "-c", "import sys;sys.stdin.close();print('failure');sys.exit(7)"],
            b"x" * 1000000, 5, 1024)
        self.assertEqual(rc, 7)
        self.assertIn(b"failure", out)
        self.assertFalse(timed_out or overflow)

    def test_descendants_retaining_pipes_are_cleaned(self):
        with tempfile.TemporaryDirectory() as root:
            marker = Path(root) / "escaped.txt"
            child = "import time,pathlib;time.sleep(1);pathlib.Path(" + repr(str(marker)) + ").write_text('escaped')"
            parent = "import subprocess,sys,time;time.sleep(.1);subprocess.Popen([sys.executable,'-c'," + repr(child) + "]);print('spawned',flush=True);time.sleep(30)"
            _, out, _, timed_out, _ = communicate_bounded([sys.executable, "-c", parent], b"", .6, 1024)
            self.assertIn(b"spawned", out)
            self.assertTrue(timed_out)
            time.sleep(.8)
            self.assertFalse(marker.exists())

    def test_pipe_threads_are_joined(self):
        before = set(threading.enumerate())
        communicate_bounded([sys.executable, "-c", "print('done')"], b"", 5, 1024)
        self.assertEqual(set(threading.enumerate()), before)


@unittest.skipUnless(os.name == "nt", "requires native Windows/NTFS; not validated on POSIX")
class NativeWindowsFilesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "数据"
        self.services = create_services(self.root, ("writer", "reader"), git_runner=DockerGitRunner())
        self.local = self.services.local_tools
        self.ws = self.local.workspace_for("writer")
        self.directory = self.root / "workspaces" / sha256(b"writer").hexdigest()

    def call(self, name, arguments):
        return self.local.execute(ToolRequest("task", "step", uuid4().hex, "writer", name, arguments))

    def test_unicode_crud_snapshot_and_restart(self):
        ref = self.ws.write_file("notes/报告.txt", "初版".encode())
        result = self.call("update_file", {"path": "notes/报告.txt", "text": "新版"})
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(self.ws.read_artifact(ref.artifact_id), "初版".encode())
        self.assertEqual(self.ws._snapshot()["notes/报告.txt"], "新版".encode())
        self.ws.write_file("tasks/t1/old.txt", b"history")
        self.ws.write_file("tasks/t2/main.py", b"print('task2')")
        self.ws.write_file("tasks/t2/slides.html", "<h1>报告</h1>".encode())
        self.assertEqual(set(self.ws._execution_snapshot("tasks/t2/main.py")),
                         {"tasks/t2/main.py", "tasks/t2/slides.html"})
        listed = self.call("list_files", {"prefix": "tasks/t2", "limit": 1})
        self.assertEqual(listed.status, "succeeded", listed)
        self.assertEqual(listed.data["next_after"], "main.py")
        new = create_services(self.root, ("writer", "reader"))
        self.assertEqual(new.local_tools.workspace_for("writer")._read_file("notes/报告.txt"), "新版".encode())
        self.assertEqual(self.call("delete_file", {"path": "notes/报告.txt"}).status, "succeeded")
        self.assertFalse((self.directory / "notes" / "报告.txt").exists())

    def test_parent_directory_cannot_be_swapped_during_io(self):
        self.ws.write_file("notes/file.txt", b"safe")
        with self.ws._windows.parent("notes/file.txt"):
            with self.assertRaises(PermissionError):
                os.replace(self.directory / "notes", self.directory / "moved")
            self.assertEqual(self.ws._read_file("notes/file.txt"), b"safe")

    def test_junction_parent_is_denied(self):
        self.ws.write_file("seed.txt", b"safe")
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_bytes(b"protected")
        link = self.directory / "junction"
        env = dict(os.environ, NLP_C_TEST_LINK=str(link), NLP_C_TEST_TARGET=str(outside))
        # Fixed command text: paths are quoted environment values, not concatenated
        # shell syntax. Avoid list2cmdline's CRT quote escaping for cmd.exe itself.
        result = subprocess.run('cmd.exe /d /v:off /c mklink /J "%NLP_C_TEST_LINK%" "%NLP_C_TEST_TARGET%"',
                                env=env, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        try:
            for tool, args in (("read_file", {"path": "junction/secret.txt"}),
                               ("create_file", {"path": "junction/new.txt", "text": "bad"})):
                self.assertEqual(self.call(tool, args).status, "denied")
            with self.assertRaises(AccessDenied):
                self.ws._snapshot()
            self.assertEqual(self.call("list_files", {"prefix": "junction"}).status, "denied")
            self.assertFalse((outside / "new.txt").exists())
        finally:
            os.rmdir(link)

    def test_hardlinks_and_directory_leaf_are_denied(self):
        self.ws.write_file("seed.txt", b"safe")
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_bytes(b"protected")
        os.link(outside, self.directory / "link.txt")
        (self.directory / "folder.txt").mkdir()
        for path in ("link.txt", "folder.txt"):
            self.assertEqual(self.call("read_file", {"path": path}).status, "denied")
            self.assertEqual(self.call("update_file", {"path": path, "text": "bad"}).status, "denied")
        self.assertEqual(outside.read_bytes(), b"protected")

    def test_concurrent_creates_never_overwrite(self):
        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(lambda i: self.call("create_file", {"path": "one.txt", "text": str(i)}), range(6)))
        self.assertEqual(sum(r.status == "succeeded" for r in results), 1)
        self.assertEqual(sum(r.status == "failed" for r in results), 5)
