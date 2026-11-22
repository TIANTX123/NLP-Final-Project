"""Opt-in real Git objects in offline Docker volumes; no GitHub or push calls."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from local_tools import DockerGitRunner, DockerRunner, FileLocalTools
from local_tools.docker_runner import _communicate_bounded
from local_tools.workspace import CommandResult


@unittest.skipUnless(os.environ.get("NLP_C_GIT_TESTS") == "1", "opt-in real offline Git integration")
class GitIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = DockerGitRunner()
        cls.image = cls.runner._runtime._resolve_image()
        cls.before = cls.containers()

    @staticmethod
    def containers():
        p = subprocess.run(["docker", "ps", "-aq", "--filter", "label=nlp.c.git.execution=true"],
                           check=True, capture_output=True, text=True, timeout=10)
        return set(p.stdout.split())

    @classmethod
    def tearDownClass(cls):
        if cls.containers() - cls.before:
            raise AssertionError("Git containers leaked")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "runtime"
        self.local = self.new_local()
        self.ws = self.local.workspace_for("writer")
        self.ws.write_file("tasks/t1/clean.py", b"print('must not execute')\n")
        self.ws.write_file("tasks/t1/cleaned.txt", b"alpha\nbeta\n")
        self.addCleanup(self.remove_volumes)

    def new_local(self):
        return FileLocalTools(self.root, ("writer", "researcher"), git_runner=self.runner)

    def rows(self):
        with self.local._storage.transaction() as db:
            return [dict(row) for row in db.execute("SELECT * FROM git_repositories")]

    def remove_volumes(self):
        for row in self.rows():
            p = subprocess.run(["docker", "volume", "rm", row["volume"]],
                               capture_output=True, text=True, timeout=10)
            if p.returncode and "no such volume" not in p.stderr.lower():
                raise AssertionError("Failed to clean test-owned volume: " + p.stderr)

    def commit(self, workspace=None, task="t1", paths=("clean.py", "cleaned.txt"), message="Task snapshot"):
        result = (workspace or self.ws).run_command(
            ("git", "-C", "tasks/" + task, "commit", "-m", message, "--", *paths), 20)
        self.assertEqual(result.exit_code, 0, result)
        return json.loads(result.stdout)

    def head(self, workspace=None, task="t1"):
        return (workspace or self.ws).run_command(
            ("git", "-C", "tasks/" + task, "rev-parse", "--verify", "HEAD"), 20)

    def inspect(self, row, *args):
        return subprocess.run(["docker", "run", "--rm", "--pull=never", "--network=none", "--read-only",
                               "--user=65534:65534", "--cap-drop=ALL",
                               "--mount", f'type=volume,src={row["volume"]},dst=/state,readonly',
                               "--entrypoint=git", self.image, "--git-dir=/state/repo.git", *args],
                              check=True, capture_output=True, timeout=10).stdout

    def mutate_fixture(self, row, source):
        # Test-only corruption/fault setup. No such API is exposed to an Agent.
        subprocess.run(["docker", "run", "--rm", "--pull=never", "--network=none", "--read-only",
                        "--user=65534:65534", "--cap-drop=ALL",
                        "--mount", f'type=volume,src={row["volume"]},dst=/state',
                        "--entrypoint=python", self.image, "-I", "-B", "-c", source],
                       check=True, capture_output=True, timeout=10)

    def test_real_tree_contains_exact_selected_bytes_and_root_history(self):
        self.ws.write_file("tasks/t1/unselected.txt", b"private draft")
        self.ws.write_file("tasks/t2/other.txt", b"other task")
        first = self.commit()
        row, = self.rows()
        self.assertEqual(self.inspect(row, "ls-tree", "-r", "--name-only", first["commit_id"]),
                         b"clean.py\ncleaned.txt\n")
        self.assertEqual(self.inspect(row, "show", first["commit_id"] + ":cleaned.txt"), b"alpha\nbeta\n")
        self.assertNotIn(b"\nparent ", self.inspect(row, "cat-file", "commit", first["commit_id"]))
        self.assertEqual(self.commit(paths=("cleaned.txt", "clean.py")), first)
        self.ws.write_file("tasks/t1/cleaned.txt", b"new version\n")
        second = self.commit()
        self.assertNotEqual(second["commit_id"], first["commit_id"])
        self.assertNotIn(b"\nparent ", self.inspect(row, "cat-file", "commit", second["commit_id"]))
        self.assertEqual(self.inspect(row, "show", first["commit_id"] + ":cleaned.txt"), b"alpha\nbeta\n")

    def test_html_is_preserved_in_real_git_candidate(self):
        content = '<!doctype html><meta charset="utf-8"><h1>幻灯片</h1>'.encode()
        ref = self.ws.write_file("tasks/t1/slides.html", content)
        self.assertEqual(ref.media_type, "text/html")
        result = self.commit(paths=("slides.html",))
        row, = self.rows()
        self.assertEqual(self.inspect(row, "ls-tree", "-r", "--name-only", result["commit_id"]), b"slides.html\n")
        self.assertEqual(self.inspect(row, "show", result["commit_id"] + ":slides.html"), content)

    def test_exported_json_csv_are_supported_in_git_candidates(self):
        self.ws.write_file("tasks/t1/data.json", b'{"cancelled":1}')
        self.ws.write_file("tasks/t1/events.csv", b"id,status\n1,cancelled\n")
        result = self.commit(paths=("data.json", "events.csv"))
        row, = self.rows()
        self.assertEqual(self.inspect(row, "show", result["commit_id"] + ":data.json"), b'{"cancelled":1}')
        self.assertEqual(self.inspect(row, "show", result["commit_id"] + ":events.csv"), b"id,status\n1,cancelled\n")

    def test_other_agents_and_tasks_use_separate_persistent_repositories(self):
        first = self.commit()
        other = self.local.workspace_for("researcher")
        other.write_file("tasks/t1/secret.txt", b"researcher only")
        second = self.commit(other, paths=("secret.txt",))
        self.ws.write_file("tasks/t2/report.md", b"task two")
        third = self.commit(task="t2", paths=("report.md",))
        rows = self.rows()
        self.assertEqual(len({row["volume"] for row in rows}), 3)
        expected = {("writer", "t1"): first, ("researcher", "t1"): second, ("writer", "t2"): third}
        for row in rows:
            refs = self.inspect(row, "for-each-ref", "--format=%(objectname)").decode().split()
            self.assertEqual(refs, [expected[row["agent_id"], row["task_key"]]["commit_id"]])
        with self.assertRaises(FileNotFoundError):
            self.commit(paths=("secret.txt",))

    def test_restart_and_head_do_not_depend_on_mutable_work_files(self):
        first = self.commit()
        self.ws._delete("tasks/t1/clean.py")
        self.ws._delete("tasks/t1/cleaned.txt")
        result = self.head(self.new_local().workspace_for("writer"))
        self.assertEqual(result.exit_code, 0, result)
        self.assertEqual(result.stdout.strip(), first["commit_id"])

    def test_simultaneous_service_instances_deduplicate_real_commit(self):
        other = self.new_local().workspace_for("writer")
        with ThreadPoolExecutor(2) as pool:
            a, b = pool.submit(self.commit), pool.submit(self.commit, other)
            self.assertEqual(a.result(timeout=25), b.result(timeout=25))
        with self.local._storage.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM git_candidates").fetchone()[0], 1)
        self.assertEqual(len(self.rows()), 1)

    def test_other_agents_can_write_while_git_executes_and_lock_timeout_is_bounded(self):
        entered, release = threading.Event(), threading.Event()
        original = self.runner.execute

        def blocked(*args):
            if args[2] == "create":
                entered.set()
                if not release.wait(5):
                    raise AssertionError("Test did not release worker")
            return original(*args)

        with patch.object(self.runner, "execute", side_effect=blocked), ThreadPoolExecutor(2) as pool:
            pending = pool.submit(self.commit)
            self.assertTrue(entered.wait(5))
            try:
                other = self.local.workspace_for("researcher")
                ref = pool.submit(other.write_file, "parallel.txt", b"parallel").result(timeout=2)
                self.assertEqual(other.read_artifact(ref.artifact_id), b"parallel")
                timed = self.new_local().workspace_for("writer").run_command(
                    ("git", "-C", "tasks/t1", "rev-parse", "--verify", "HEAD"), .05)
                self.assertTrue(timed.timed_out)
            finally:
                release.set()
            pending.result(timeout=20)

    def test_lost_result_recovers_exact_frozen_commit_after_workspace_changes(self):
        original = self.runner.execute
        committed = []

        def lose_ack(*args):
            result = original(*args)
            if args[2] == "create":
                self.assertEqual(result.exit_code, 0, result)
                committed.append(json.loads(result.stdout))
                return CommandResult(None, "", "simulated lost acknowledgement", False)
            return result

        with patch.object(self.runner, "execute", side_effect=lose_ack):
            result = self.ws.run_command(("git", "-C", "tasks/t1", "commit", "-m", "Snapshot",
                                          "--", "cleaned.txt"), 20)
        self.assertIsNone(result.exit_code)
        self.ws.write_file("tasks/t1/cleaned.txt", b"later changes must not enter recovery")
        recovered = self.head(self.new_local().workspace_for("writer"))
        self.assertEqual(recovered.exit_code, 0, recovered)
        self.assertEqual(recovered.stdout.strip(), committed[0]["commit_id"])
        self.assertEqual(self.inspect(self.rows()[0], "show", recovered.stdout.strip() + ":cleaned.txt"),
                         b"alpha\nbeta\n")

    def test_crash_before_creation_recovers_from_intent_not_current_files(self):
        original = self.runner.execute

        def before_create(*args):
            if args[2] == "create":
                raise OSError("simulated worker loss before object creation")
            return original(*args)

        with patch.object(self.runner, "execute", side_effect=before_create):
            result = self.ws.run_command(("git", "-C", "tasks/t1", "commit", "-m", "Snapshot",
                                          "--", "cleaned.txt"), 20)
        self.assertIsNone(result.exit_code)
        self.ws._delete("tasks/t1/cleaned.txt")
        recovered = self.head()
        self.assertEqual(recovered.exit_code, 0, recovered)
        self.assertEqual(self.inspect(self.rows()[0], "show", recovered.stdout.strip() + ":cleaned.txt"),
                         b"alpha\nbeta\n")

    def test_missing_volume_is_not_silently_recreated(self):
        self.commit()
        row, = self.rows()
        subprocess.run(["docker", "volume", "rm", row["volume"]], check=True, capture_output=True, timeout=10)
        self.assertIsNone(self.head().exit_code)
        found = subprocess.run(["docker", "volume", "inspect", row["volume"]], capture_output=True, timeout=10)
        self.assertNotEqual(found.returncode, 0)

    def test_corrupt_completed_object_is_not_rebuilt_or_reported_successful(self):
        first = self.commit()
        row, = self.rows()
        oid = first["commit_id"]
        self.mutate_fixture(row, f"from pathlib import Path; Path('/state/repo.git/objects/{oid[:2]}/{oid[2:]}').unlink()")
        result = self.head()
        self.assertNotEqual(result.exit_code, 0, result)
        result = self.ws.run_command(("git", "-C", "tasks/t1", "commit", "-m", "Task snapshot",
                                      "--", "clean.py", "cleaned.txt"), 20)
        self.assertNotEqual(result.exit_code, 0, result)

    def test_unicode_option_like_paths_and_messages_are_data(self):
        names = ("-option.txt", "报告/空 格.md", "comma,name.txt")
        for name in names:
            self.ws.write_file("tasks/t1/" + name, b"literal")
        result = self.commit(paths=names, message="literal $(touch /state/should-not-exist) `id`")
        self.assertEqual({entry["path"] for entry in result["files"]}, set(names))
        row, = self.rows()
        self.mutate_fixture(row, "from pathlib import Path; assert not Path('/state/should-not-exist').exists()")

    def test_actual_worker_interruption_is_cleaned_and_can_be_recovered(self):
        self.commit()
        self.ws.write_file("tasks/t1/cleaned.txt", b"frozen for interrupted worker")

        def interrupt(argv, payload, timeout, limit):
            modified = [*argv[:-1], "import time; time.sleep(30)\n" + argv[-1]]
            return _communicate_bounded(modified, payload, .1, limit)

        with patch("local_tools.git_runner._communicate_bounded", side_effect=interrupt):
            result = self.ws.run_command(("git", "-C", "tasks/t1", "commit", "-m", "Interrupted",
                                          "--", "cleaned.txt"), 10)
        self.assertIsNone(result.exit_code)
        self.assertTrue(result.timed_out)
        self.assertEqual(self.containers(), self.before)
        recovered = self.head()
        self.assertEqual(recovered.exit_code, 0, recovered)
        self.assertEqual(self.inspect(self.rows()[0], "show", recovered.stdout.strip() + ":cleaned.txt"),
                         b"frozen for interrupted worker")

    def test_worker_deadline_is_reported_as_timeout(self):
        self.commit()

        def expire(argv, *args):
            source = argv[-1].replace('DEADLINE = time.monotonic() + request["timeout"]',
                                     'DEADLINE = time.monotonic() - 1')
            return _communicate_bounded([*argv[:-1], source], *args)

        with patch("local_tools.git_runner._communicate_bounded", side_effect=expire):
            result = self.head()
        self.assertIsNone(result.exit_code)
        self.assertTrue(result.timed_out)
        self.assertEqual(self.head().exit_code, 0)

    def test_volume_lock_serializes_workers_even_without_the_host_service_lock(self):
        self.commit()
        row, = self.rows()
        with self.local._storage.transaction() as db:
            payload = json.loads(db.execute("SELECT input_json FROM git_candidates").fetchone()[0])
        gate = threading.Barrier(2)

        def inspect_critical_section(argv, *args):
            original = '            initialize(request["token"], op == "init")'
            guarded = '''            marker = Path('/state/test-active-worker')
            if marker.exists():
                raise ValueError('concurrent workers entered the same volume')
            marker.touch()
            time.sleep(.3)
            marker.unlink()
''' + original
            source = argv[-1].replace(original, guarded)
            gate.wait(timeout=5)
            return _communicate_bounded([*argv[:-1], source], *args)

        with patch("local_tools.git_runner._communicate_bounded", side_effect=inspect_critical_section), \
             ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(self.runner.execute, row["volume"], row["token"], "verify", payload, 10)
                       for _ in range(2)]
            for future in futures:
                result = future.result(timeout=15)
                self.assertEqual(result.exit_code, 0, result)

    def test_container_has_no_network_host_secrets_or_other_volumes_and_hooks_do_not_run(self):
        probes = []
        probe = '''import os,json,socket,pathlib,sys
try:
 socket.create_connection(('1.1.1.1',53),timeout=.1).close(); network=True
except OSError:
 network=False
try:
 pathlib.Path('/etc/c-git-test').write_text('bad'); root_write=True
except OSError:
 root_write=False
print(json.dumps(dict(uid=os.getuid(),network=network,root_write=root_write,
 secret=os.getenv('NLP_C_GIT_SECRET'),git_env=os.getenv('GIT_CONFIG_COUNT'),
 mounts=pathlib.Path('/proc/self/mountinfo').read_text(),
 socket=pathlib.Path('/var/run/docker.sock').exists())),file=sys.stderr)
'''

        def instrument(argv, *args):
            self.assertIn("--network=none", argv)
            self.assertIn("--cap-drop=ALL", argv)
            self.assertIn("--security-opt=no-new-privileges:true", argv)
            modified = [*argv[:-1], probe + argv[-1]]
            result = _communicate_bounded(modified, *args)
            probes.append(json.loads(result[2].decode().splitlines()[0]))
            return result

        with patch.dict(os.environ, {"NLP_C_GIT_SECRET": "must not leak", "GIT_CONFIG_COUNT": "999"}), \
             patch("local_tools.git_runner._communicate_bounded", side_effect=instrument):
            self.commit()
        for p in probes:
            self.assertEqual(p["uid"], 65534)
            self.assertFalse(p["network"] or p["root_write"] or p["socket"])
            self.assertIsNone(p["secret"])
            self.assertIsNone(p["git_env"])
            self.assertNotIn(str(self.root), p["mounts"])
        row, = self.rows()
        self.mutate_fixture(row, "from pathlib import Path; p=Path('/state/repo.git/hooks'); p.mkdir(exist_ok=True); "
                            "f=p/'reference-transaction'; f.write_text('#!/bin/sh\\ntouch /state/hook-ran\\nexit 1\\n'); f.chmod(0o755)")
        self.commit(message="Another snapshot")
        self.mutate_fixture(row, "from pathlib import Path; assert not Path('/state/hook-ran').exists()")
        # The existing Python channel never gets the Git volume, even in the same service root.
        local = FileLocalTools(self.root, ("writer",), runner=DockerRunner())
        ws = local.workspace_for("writer")
        ws.write_file("probe.py", b"from pathlib import Path\nassert not Path('/state').exists()\nprint('isolated')\n")
        self.assertEqual(ws.run_command(("python", "probe.py"), 5).exit_code, 0)


if __name__ == "__main__":
    unittest.main()
