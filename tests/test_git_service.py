"""Policy, persistence and fault checks without Docker or a remote service."""

from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from local_tools import DockerGitRunner, FileLocalTools, create_services
from local_tools.sandbox import AccessDenied
from local_tools.workspace import CommandResult


@unittest.skipIf(os.name == "nt", "POSIX Git backend is not enabled on Windows")
class GitPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runner = DockerGitRunner()
        self.local = FileLocalTools(self.root, ("writer", "researcher"), git_runner=self.runner)
        self.ws = self.local.workspace_for("writer")
        self.ws.write_file("tasks/task-1/report.md", b"# Report\n")

    def commit(self, *paths, message="Snapshot"):
        return ("git", "-C", "tasks/task-1", "commit", "-m", message, "--", *(paths or ("report.md",)))

    def test_git_is_opt_in_and_remains_a_d_owned_tool(self):
        disabled = FileLocalTools(self.root / "disabled", ("writer",))
        with self.assertRaises(AccessDenied):
            disabled.workspace_for("writer").run_command(self.commit(), 10)
        self.assertFalse(any(spec.name.startswith("git") for spec in self.local.list_tools()))
        c = create_services(self.root, (agent for agent in ("writer", "researcher")), git_runner=self.runner)
        self.assertIs(c.local_tools.workspace_for("writer")._git_service.runner, self.runner)

    def test_only_exact_offline_grammar_is_accepted(self):
        bad = [("git", "commit"), ("git", "-C", "/tmp", "commit"),
               ("git", "-C", "tasks/../other", "rev-parse", "--verify", "HEAD"),
               ("git", "-C", "tasks/task-1", "push", "origin", "HEAD"),
               ("git", "-C", "tasks/task-1", "ls-remote", "origin"),
               ("git", "-C", "tasks/task-1", "add", "."),
               ("git", "-C", "tasks/task-1", "rev-parse", "--verify", "HEAD~1"),
               self.commit("../report.md"), self.commit("/report.md"),
               self.commit(".git/report.md"), self.commit("report.md", "report.md"),
               self.commit("report.md/child.txt", "report.md"),
               self.commit("bad\x7f.txt"), self.commit(message="x\ny"), self.commit(message=" ")]
        with patch.object(self.runner, "execute") as run:
            for argv in bad:
                with self.subTest(argv=argv), self.assertRaises((ValueError, AccessDenied)):
                    self.ws.run_command(argv, 10)
            run.assert_not_called()

    def test_invalid_timeout_and_missing_head_do_not_create_volumes(self):
        with patch.object(self.runner, "execute") as run:
            for timeout in (False, 0, -1, float("nan"), float("inf"), 1000):
                with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                    self.ws.run_command(self.commit(), timeout)
            result = self.ws.run_command(("git", "-C", "tasks/task-1", "rev-parse", "--verify", "HEAD"), 5)
            self.assertEqual(result.exit_code, 1)
            run.assert_not_called()

    def test_file_types_links_and_limits_rejected_before_execution(self):
        base = self.ws._directory / self.ws._key / "tasks/task-1"
        try:
            (base / "link.txt").symlink_to(base / "report.md")
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                self.skipTest("Windows用户没有创建符号链接的权限。")
            raise
        (base / "hard.txt").hardlink_to(base / "report.md")
        with patch.object(self.runner, "execute") as run:
            for path in ("link.txt", "hard.txt", "report.md", "missing.txt", "config.json"):
                with self.subTest(path=path), self.assertRaises((ValueError, PermissionError, FileNotFoundError)):
                    self.ws.run_command(self.commit(path), 10)
            (base / "hard.txt").unlink()
            for i in range(5):
                self.ws.write_file(f"tasks/task-1/large{i}.txt", b"x" * (2 * 1024 * 1024))
            with self.assertRaises(ValueError):
                self.ws.run_command(self.commit(*(f"large{i}.txt" for i in range(5))), 10)
            run.assert_not_called()

    def test_bad_backend_success_is_not_registered_and_frozen_input_survives(self):
        def invalid(volume, token, operation, payload, timeout):
            return CommandResult(0, json.dumps({"initialized": True} if operation == "init" else
                                              {"commit_id": "fake"}), "", False)
        with patch.object(self.runner, "execute", side_effect=invalid):
            result = self.ws.run_command(self.commit(), 10)
        self.assertIsNone(result.exit_code)
        with self.local._storage.transaction() as db:
            candidate, = db.execute("SELECT * FROM git_candidates").fetchall()
        self.assertIsNone(candidate["result_json"])
        saved = json.loads(candidate["input_json"])
        self.assertEqual(saved["spec"]["files"][0]["sha256"], sha256(b"# Report\n").hexdigest())
        self.ws.write_file("tasks/task-1/report.md", b"changed")
        with patch.object(self.runner, "execute") as run:
            self.assertIsNone(self.ws.run_command(self.commit(), 10).exit_code)
            run.assert_not_called()

    def test_backend_loss_and_database_failure_do_not_report_success(self):
        with patch.object(self.runner, "execute", side_effect=OSError("lost daemon")):
            self.assertIsNone(self.ws.run_command(self.commit(), 10).exit_code)
        with patch.object(self.local._storage, "transaction", side_effect=sqlite3.OperationalError("disk error")):
            self.assertIsNone(self.ws.run_command(self.commit(), 10).exit_code)

    def test_version_two_database_upgrade_keeps_existing_artifacts(self):
        ref = self.ws.write_file("keep.txt", b"preserved")
        with closing(sqlite3.connect(self.root / "state.sqlite3")) as db, db:
            db.execute("DROP TABLE git_publications")
            db.execute("DROP TABLE git_candidates")
            db.execute("DROP TABLE git_repositories")
            db.execute("PRAGMA user_version=2")
        upgraded = FileLocalTools(self.root, ("writer",), git_runner=self.runner)
        self.assertEqual(upgraded.workspace_for("writer").read_artifact(ref.artifact_id), b"preserved")
        with upgraded._storage.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 6)

    def test_concurrent_lock_creation_and_exclusion(self):
        other = FileLocalTools(self.root, ("writer",), git_runner=self.runner).workspace_for("writer")
        for i in range(20):
            gate = threading.Barrier(2)
            active = []

            def enter(service):
                gate.wait()
                with service._lock("writer", f"lock-{i}", time.monotonic() + 2):
                    self.assertFalse(active)
                    active.append(True)
                    time.sleep(.001)
                    active.pop()

            with ThreadPoolExecutor(2) as pool:
                futures = [pool.submit(enter, ws._git_service) for ws in (self.ws, other)]
                for future in futures:
                    future.result(timeout=3)


if __name__ == "__main__":
    unittest.main()
