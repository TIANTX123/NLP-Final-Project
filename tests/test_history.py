"""Task-to-task file reuse, HTML delivery, and bounded execution selection."""

from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from contracts import Subtask, TaskRun, ToolRecord, ToolRequest
from local_tools import DockerRunner, FileLocalTools
from local_tools.docker_runner import Execution
from local_tools.workspace import CommandResult


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "runtime"
        self.runner = DockerRunner()
        self.local = FileLocalTools(self.root, ("writer", "reader"), runner=self.runner)
        self.ws = self.local.workspace_for("writer")
        self.records = []

    def call(self, name, arguments, task="t1", agent="writer"):
        request = ToolRequest(task, "step-" + agent, uuid4().hex, agent, name, arguments)
        result = self.local.execute(request)
        now = datetime.now(timezone.utc)
        self.records.append(ToolRecord(request, result, now, now))
        return result

    def create(self, path, text="saved", task="t1", agent="writer"):
        result = self.call("create_file", {"path": path, "text": text}, task, agent)
        self.assertEqual(result.status, "succeeded", result)
        return result.artifacts[0]

    def publish(self, refs, task):
        now = datetime.now(timezone.utc)
        steps = tuple(Subtask("step-" + agent, task, None, "user", agent, "test", (), "completed")
                      for agent in ("writer", "reader"))
        run = TaskRun(task, "test", "completed", now, now, now, 0., (), steps,
                      tuple(r for r in self.records if r.request.task_id == task),
                      tuple(refs), "done", None, (), (), ())
        self.local.publish_run(run)

    def test_html_crud_share_and_immutable_evidence(self):
        text = '<!doctype html><meta charset="utf-8"><h1>半导体</h1><script>let slide=0;</script>'
        ref = self.create("tasks/t1/slides.html", text)
        self.assertEqual(ref.media_type, "text/html")
        self.assertEqual(self.call("read_file", {"path": ref.name}).data["text"], text)
        changed = self.call("update_file", {"path": ref.name, "text": "<h1>新版</h1>"})
        self.assertEqual(changed.status, "succeeded")
        shared = self.call("share_artifact", {"artifact_id": ref.artifact_id, "receiver": "reader"})
        self.assertEqual(shared.status, "succeeded", shared)
        self.assertEqual(shared.artifacts[0].media_type, "text/html")
        self.assertEqual(self.call("delete_file", {"path": ref.name}).status, "succeeded")
        self.publish((ref, shared.artifacts[0]), "t1")
        self.assertEqual(self.local.read_evidence("t1", ref.artifact_id), text.encode())
        self.assertEqual(self.local.read_evidence("t1", shared.artifacts[0].artifact_id), text.encode())
        with self.assertRaises(PermissionError):
            self.local.read_evidence("t2", ref.artifact_id)

    def test_list_pages_directories_latest_versions_and_restart(self):
        for name in ("a.txt", "b.html", "c.py"):
            self.create("tasks/t1/" + name)
        last = self.call("update_file", {"path": "tasks/t1/a.txt", "text": "updated"}).artifacts[0]
        self.create("tasks/t2/新文件.md", task="t2")
        self.local = FileLocalTools(self.root, ("writer", "reader"))
        top = self.call("list_files", {"prefix": ""}, "t2")
        self.assertEqual(top.data["entries"], [{"path": "tasks", "kind": "directory"}])
        tasks = self.call("list_files", {"prefix": "tasks"}, "t2")
        self.assertEqual([e["path"] for e in tasks.data["entries"]], ["tasks/t1", "tasks/t2"])
        first = self.call("list_files", {"prefix": "tasks/t1", "limit": 2}, "t2")
        self.assertEqual(first.data["next_after"], "b.html")
        self.assertEqual(first.data["entries"][0]["latest_artifact_id"], last.artifact_id)
        self.assertEqual(first.data["entries"][0]["source_task_id"], "t1")
        second = self.call("list_files", {"prefix": "tasks/t1", "after": first.data["next_after"], "limit": 2}, "t2")
        self.assertEqual([e["path"] for e in second.data["entries"]], ["tasks/t1/c.py"])
        self.assertIsNone(second.data["next_after"])
        self.assertEqual(self.call("read_file", {"path": "tasks/t1/a.txt"}, "t2").data["text"], "updated")

    def test_listing_does_not_read_contents_or_apply_execution_budget(self):
        for i in range(140):
            self.ws.write_file(f"history/{i:03}.txt", b"data")
        with patch.object(self.ws, "_read_file", side_effect=AssertionError("must not read content")):
            after, paths = "", []
            while True:
                result = self.call("list_files", {"prefix": "history", "after": after, "limit": 50})
                self.assertEqual(result.status, "succeeded", result)
                paths.extend(e["path"] for e in result.data["entries"])
                after = result.data["next_after"]
                if after is None:
                    break
        self.assertEqual(len(paths), 140)
        self.assertEqual(len(set(paths)), 140)

    def test_listing_empty_deleted_and_agent_isolation(self):
        self.create("tasks/t1/secret.html")
        empty = self.call("list_files", {"prefix": ""}, agent="reader")
        self.assertEqual(empty.data, {"entries": [], "next_after": None})
        self.call("delete_file", {"path": "tasks/t1/secret.html"})
        result = self.call("list_files", {"prefix": "tasks/t1"})
        self.assertEqual(result.data["entries"], [])

    def test_listing_rejects_bad_arguments_and_links(self):
        for args in ({"prefix": "../outside"}, {"prefix": "/tmp"},
                     {"prefix": "tasks//t1"}, {"prefix": "", "after": "a/b"},
                     {"prefix": "", "limit": True}, {"prefix": "", "limit": 101},
                     {"prefix": "", "limit": 0}, {"prefix": "", "agent_id": "reader"}):
            self.assertIn(self.call("list_files", args).status, {"failed", "denied"})
        self.create("seed.txt")
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("private", encoding="utf-8")
        directory = self.ws._directory / self.ws._key
        os.link(outside, directory / "link.txt")
        self.assertEqual(self.call("list_files", {"prefix": ""}).status, "denied")
        (directory / "link.txt").unlink()
        try:
            (directory / "escape").symlink_to(self.tmp.name, target_is_directory=True)
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                self.skipTest("Windows用户没有创建符号链接的权限。")
            raise
        self.assertEqual(self.call("list_files", {"prefix": "escape"}).status, "denied")

    def test_reuse_after_restart_binds_new_task_and_preserves_old_evidence(self):
        old = self.create("tasks/t1/slides.html", "<h1>old</h1>")
        self.publish((old,), "t1")
        self.call("update_file", {"path": old.name, "text": "<h1>edited</h1>"})
        self.local = FileLocalTools(self.root, ("writer", "reader"))
        with self.assertRaises(PermissionError):
            self.publish((old,), "t2")
        result = self.call("reuse_artifact", {"artifact_id": old.artifact_id, "path": "tasks/t2/slides.html"}, "t2")
        self.assertEqual(result.status, "succeeded", result)
        new = result.artifacts[0]
        self.assertNotEqual(new.artifact_id, old.artifact_id)
        self.assertEqual(new.media_type, "text/html")
        self.assertEqual(self.local.execute(self.records[-1].request), result)
        self.publish((new,), "t2")
        self.assertEqual(self.local.read_evidence("t2", new.artifact_id), b"<h1>old</h1>")
        self.assertEqual(self.local.read_evidence("t1", old.artifact_id), b"<h1>old</h1>")

    def test_reuse_requires_ownership_same_type_and_new_path(self):
        ref = self.create("tasks/t1/report.html")
        args = {"artifact_id": ref.artifact_id, "path": "tasks/t2/report.html"}
        self.assertEqual(self.call("reuse_artifact", args, "t2", "reader").status, "denied")
        self.assertEqual(self.call("reuse_artifact", {**args, "path": ref.name}, "t2").status, "failed")
        self.assertEqual(self.call("reuse_artifact", {**args, "path": "renamed.py"}, "t2").status, "failed")
        self.assertEqual(self.call("reuse_artifact", {**args, "path": "../escape.html"}, "t2").status, "denied")
        shared = self.call("share_artifact", {"artifact_id": ref.artifact_id, "receiver": "reader"})
        args["artifact_id"] = shared.artifacts[0].artifact_id
        result = self.call("reuse_artifact", args, "t2", "reader")
        self.assertEqual(result.status, "succeeded", result)

    def prepare_script(self):
        self.create("tasks/t2/main.py", "print('test')", "t2")
        self.create("tasks/t2/input.txt", task="t2")
        return {"script": "tasks/t2/main.py", "path": "tasks/t2/input.txt", "mode": "cli",
                "output": "tasks/t2/out.html"}

    def test_old_tasks_do_not_exhaust_current_snapshot_file_or_byte_limits(self):
        for i in range(130):
            self.ws.write_file(f"tasks/t1/{i}.txt", b"old")
        for i in range(5):
            self.ws.write_file(f"tasks/t1/large{i}.txt", b"x" * (2 * 1024 * 1024))
        self.ws.write_file("handoffs/old/report.txt", b"unrelated")
        args = self.prepare_script()
        with patch.object(self.runner, "run", return_value=Execution(CommandResult(0, "", "", False),
                          {args["output"]: b"<h1>new</h1>"})) as run:
            result = self.call("run_script", args, "t2")
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(set(run.call_args.args[0]), {args["script"], args["path"]})
        self.assertEqual(result.artifacts[0].media_type, "text/html")
        with patch.object(self.runner, "run", return_value=Execution(CommandResult(0, "", "", False))) as run:
            self.ws.run_command(("python", args["script"]), 2)
        self.assertTrue(all(p.startswith("tasks/t2/") for p in run.call_args.args[0]))

    def test_explicit_selection_preserves_paths_and_skips_unselected_files(self):
        args = self.prepare_script()
        self.create("tasks/t1/source.txt", "history")
        self.create("handoffs/copy/helper.py", "def helper(): pass")
        self.create("tasks/t2/unused.txt", "not selected", "t2")
        args.update(path="tasks/t1/source.txt", files=["handoffs/copy/helper.py"])
        with patch.object(self.runner, "run", return_value=Execution(CommandResult(0, "", "", False),
                          {args["output"]: b"html"})) as run:
            result = self.call("run_script", args, "t2")
        self.assertEqual(result.status, "succeeded", result)
        self.assertEqual(set(run.call_args.args[0]), {args["script"], args["path"], "handoffs/copy/helper.py"})

    def test_selected_output_still_detects_concurrent_changes(self):
        args = {**self.prepare_script(), "files": []}
        self.create(args["output"], "old", "t2")

        def execute(files, *unused, **kwargs):
            self.assertEqual(files[args["output"]], b"old")
            self.ws.write_file(args["output"], b"newer")
            return Execution(CommandResult(0, "", "", False), {args["output"]: b"overwrite"})

        with patch.object(self.runner, "run", side_effect=execute):
            result = self.call("run_script", args, "t2")
        self.assertEqual(result.status, "failed", result)
        self.assertEqual(self.ws._read_file(args["output"]), b"newer")

    def test_snapshot_rejects_invalid_selection_missing_files_and_current_overflow(self):
        args = self.prepare_script()
        for value in ("[]", ["missing.txt"], ["../secret.txt"], [True], ["a.txt", "a.txt"], ["a.txt"] * 129):
            with patch.object(self.runner, "run") as run:
                result = self.call("run_script", {**args, "files": value}, "t2")
                self.assertIn(result.status, {"failed", "denied"}, result)
                run.assert_not_called()
        for i in range(127):
            self.ws.write_file(f"tasks/t2/{i}.txt", b"current")
        with patch.object(self.runner, "run") as run:
            result = self.call("run_script", args, "t2")
            self.assertEqual(result.status, "failed", result)
            run.assert_not_called()

    def test_explicit_selection_still_enforces_aggregate_limits_and_link_policy(self):
        args = self.prepare_script()
        selected = [f"archive/{i}.txt" for i in range(5)]
        for path in selected:
            self.ws.write_file(path, b"x" * (2 * 1024 * 1024))
        with patch.object(self.runner, "run") as run:
            result = self.call("run_script", {**args, "files": selected}, "t2")
            self.assertEqual(result.status, "failed", result)
            run.assert_not_called()
        directory = self.ws._directory / self.ws._key
        os.link(directory / "archive/0.txt", directory / "tasks/t2/link.txt")
        with patch.object(self.runner, "run") as run:
            result = self.call("run_script", {**args, "files": ["tasks/t2/link.txt"]}, "t2")
            self.assertEqual(result.status, "denied", result)
            run.assert_not_called()

    def test_new_tools_advertised_without_docker_and_schema_is_detached(self):
        local = FileLocalTools(self.root, ("writer",))
        specs = {spec.name: spec for spec in local.list_tools()}
        self.assertIn("list_files", specs)
        self.assertIn("reuse_artifact", specs)
        self.assertNotIn("run_script", specs)
        specs["list_files"].input_schema["properties"]["limit"]["maximum"] = 10000
        self.assertEqual({s.name: s for s in local.list_tools()}["list_files"].input_schema["properties"]["limit"]["maximum"], 100)


if __name__ == "__main__":
    unittest.main()
