"""Behavioral tests for real C file storage, authorization and integration."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, replace
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from contracts import HumanReply, Subtask, TaskRun, ToolRecord, ToolRequest, ToolResult
from local_tools import FileLocalTools


class FileToolsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "runtime"
        self.local = FileLocalTools(self.root, ("writer", "researcher", "coordinator"))
        self.records = []

    def request(self, tool, arguments, agent="writer", task="task-1", action=None):
        return ToolRequest(task, f"step-{agent}", action or uuid4().hex, agent, tool, arguments)

    def call(self, tool, arguments, **kwargs):
        request = self.request(tool, arguments, **kwargs)
        result = self.local.execute(request)
        now = datetime.now(timezone.utc)
        self.records.append(ToolRecord(request, result, now, now))
        return result

    def create(self, path="report.md", text="first", **kwargs):
        result = self.call("create_file", {"path": path, "text": text}, **kwargs)
        self.assertEqual(result.status, "succeeded", result)
        return result.artifacts[0]

    def directory(self, agent="writer"):
        return self.root / "workspaces" / sha256(agent.encode()).hexdigest()

    def run_record(self, artifacts, task="task-1", status="completed"):
        now = datetime.now(timezone.utc)
        steps = tuple(Subtask(f"step-{agent}", task, None, "user", agent,
                              "test", (), "completed")
                      for agent in ("writer", "researcher", "coordinator"))
        return TaskRun(task, "test", status, now, now, now, 0.0, (), steps,
                       tuple(record for record in self.records if record.request.task_id == task),
                       tuple(artifacts), "done", None, (), (), ())

    def test_crud_uses_real_files_and_preserves_snapshots(self):
        first = self.create("notes/report.md", "初版\n")
        file = self.directory() / "notes/report.md"
        self.assertEqual(file.read_text(), "初版\n")
        update = self.call("update_file", {"path": "notes/report.md", "text": "新版\n"})
        self.assertEqual(update.status, "succeeded")
        self.assertNotEqual(first.artifact_id, update.artifacts[0].artifact_id)
        self.assertEqual(self.call("read_file", {"path": "notes/report.md"}).data["text"], "新版\n")
        self.assertEqual(self.call("delete_file", {"path": "notes/report.md"}).status, "succeeded")
        self.assertFalse(file.exists())
        workspace = self.local.workspace_for("writer")
        self.assertEqual(workspace.read_artifact(first.artifact_id), "初版\n".encode())
        self.assertEqual(workspace.read_artifact(update.artifacts[0].artifact_id), "新版\n".encode())

    def test_create_and_update_preconditions(self):
        self.create()
        self.assertEqual(self.call("create_file", {"path": "report.md", "text": "bad"}).status, "failed")
        self.assertEqual(self.call("update_file", {"path": "missing.txt", "text": "bad"}).status, "failed")
        self.assertEqual((self.directory() / "report.md").read_text(), "first")

    def test_agents_have_independent_same_named_files(self):
        ref = self.create("input.txt", "writer")
        self.create("input.txt", "researcher", agent="researcher")
        self.assertEqual(self.call("read_file", {"path": "input.txt"}).data["text"], "writer")
        self.assertEqual(self.call("read_file", {"path": "input.txt"}, agent="researcher").data["text"], "researcher")
        self.assertEqual(self.call("read_artifact", {"artifact_id": ref.artifact_id}, agent="researcher").status, "denied")

    def test_unknown_agents_cannot_access_or_receive(self):
        ref = self.create()
        with self.assertRaises(PermissionError):
            self.local.workspace_for("outsider")
        self.assertEqual(self.call("read_file", {"path": "report.md"}, agent="outsider").status, "denied")
        self.assertEqual(self.call("share_artifact", {"artifact_id": ref.artifact_id, "receiver": "outsider"}).status, "denied")

    def test_handoff_is_an_independent_copy_without_overwriting(self):
        ref = self.create(text="source")
        self.create(text="receiver work", agent="researcher")
        shared = self.call("share_artifact", {"artifact_id": ref.artifact_id, "receiver": "researcher"})
        self.assertEqual(shared.status, "succeeded")
        copy = shared.artifacts[0]
        self.assertEqual(copy.owner_agent_id, "researcher")
        self.assertNotEqual(ref.artifact_id, copy.artifact_id)
        self.assertEqual(self.local.workspace_for("researcher").read_artifact(copy.artifact_id), b"source")
        self.assertEqual((self.directory("researcher") / "report.md").read_text(), "receiver work")
        self.assertEqual(self.call("update_file", {"path": copy.name, "text": "edited"}, agent="researcher").status, "succeeded")
        self.assertEqual(self.local.workspace_for("writer").read_artifact(ref.artifact_id), b"source")
        self.assertEqual(self.call("share_artifact", {"artifact_id": ref.artifact_id, "receiver": "coordinator"}, agent="researcher").status, "denied")

    def test_input_inspection_uses_actual_contents(self):
        self.create("input.txt", " ALPHA \n\n beta\n")
        data = self.call("inspect_input", {"path": "input.txt"}).data
        self.assertEqual(data["line_count"], 3)
        self.assertEqual(data["blank_line_count"], 1)
        self.assertTrue(data["has_blank_lines"])
        self.assertTrue(data["has_uppercase"])
        self.assertTrue(data["has_surrounding_whitespace"])

    def test_path_traversal_and_absolute_paths_are_denied(self):
        for path in ("../outside.txt", "/tmp/outside.txt", "a/../../outside.txt", "a//b.txt",
                     "a/./b.txt", "C:\\outside.txt", "a\\b.txt", "a\x00.txt"):
            with self.subTest(path=path):
                self.assertEqual(self.call("create_file", {"path": path, "text": "bad"}).status, "denied")

    def test_extensions_content_limits_and_empty_files(self):
        self.create("empty.txt", "")
        self.create("script.py", "print('ok')")
        self.assertEqual(self.call("create_file", {"path": "report.pdf", "text": "bad"}).status, "failed")
        small = FileLocalTools(self.root, ("writer",), max_file_bytes=4)
        self.assertEqual(small.execute(self.request("create_file", {"path": "large.txt", "text": "abcde"})).status, "failed")
        workspace = small.workspace_for("writer")
        with self.assertRaises(ValueError):
            workspace.write_file("bad.txt", b"\xff")
        (self.directory() / "large.txt").write_bytes(b"12345")
        self.assertEqual(small.execute(self.request("read_file", {"path": "large.txt"})).status, "failed")

    @unittest.skipIf(os.name == "nt", "POSIX symlink fixture; Windows junction checked in test_runtime")
    def test_leaf_and_parent_symlinks_are_denied(self):
        self.create()
        outside = Path(self.temp.name) / "outside.txt"
        outside.write_text("protected")
        try:
            (self.directory() / "link.txt").symlink_to(outside)
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                self.skipTest("Windows用户没有创建符号链接的权限。")
            raise
        try:
            (self.directory() / "escape").symlink_to(outside.parent, target_is_directory=True)
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                self.skipTest("Windows用户没有创建符号链接的权限。")
            raise
        for name, args in (("read_file", {"path": "link.txt"}),
                           ("update_file", {"path": "link.txt", "text": "bad"}),
                           ("delete_file", {"path": "link.txt"}),
                           ("create_file", {"path": "escape/new.txt", "text": "bad"})):
            with self.subTest(name=name):
                self.assertEqual(self.call(name, args).status, "denied")
        self.assertEqual(outside.read_text(), "protected")
        self.assertFalse((outside.parent / "new.txt").exists())

    @unittest.skipIf(os.name == "nt", "POSIX FIFO fixture; Windows hardlink checked in test_runtime")
    def test_hardlinks_and_fifo_are_denied(self):
        self.create()
        outside = Path(self.temp.name) / "outside.txt"
        outside.write_text("protected")
        os.link(outside, self.directory() / "linked.txt")
        paths = ["linked.txt"]
        if hasattr(os, "mkfifo"):
            os.mkfifo(self.directory() / "pipe.txt")
            paths.append("pipe.txt")
        for path in paths:
            self.assertEqual(self.call("read_file", {"path": path}).status, "denied")
            self.assertEqual(self.call("update_file", {"path": path, "text": "bad"}).status, "denied")
        self.assertEqual(outside.read_text(), "protected")

    @unittest.skipIf(os.name == "nt", "POSIX symlink fixture; Windows junction checked in test_runtime")
    def test_agent_root_symlink_is_denied(self):
        try:
            self.directory().symlink_to(Path(self.temp.name), target_is_directory=True)
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                self.skipTest("Windows用户没有创建符号链接的权限。")
            raise
        self.assertEqual(self.call("create_file", {"path": "escape.txt", "text": "bad"}).status, "denied")
        self.assertFalse((Path(self.temp.name) / "escape.txt").exists())

    def test_invalid_tool_parameters_are_rejected(self):
        for tool, args in (("unknown", {}), ("create_file", {"path": "x.txt"}),
                           ("read_file", {"path": "x.txt", "agent_id": "researcher"}),
                           ("create_file", {"path": "x.txt", "text": 1})):
            self.assertEqual(self.call(tool, args).status, "failed")
        specs = self.local.list_tools()
        specs[0].input_schema["required"].clear()
        self.assertTrue(self.local.list_tools()[0].input_schema["required"])

    def test_invalid_unicode_is_reported_as_failure(self):
        result = self.call("create_file", {"path": "bad.txt", "text": "\ud800"})
        self.assertEqual(result.status, "failed")
        self.assertFalse((self.directory() / "bad.txt").exists())

    def test_repeated_action_is_not_executed_twice_even_after_restart(self):
        request = self.request("create_file", {"path": "result.txt", "text": "one"})
        first = self.local.execute(request)
        self.assertEqual(first.status, "succeeded")
        self.call("update_file", {"path": "result.txt", "text": "two"})
        restarted = FileLocalTools(self.root, ("writer",))
        self.assertEqual(restarted.execute(request), first)
        self.assertEqual((self.directory() / "result.txt").read_text(), "two")
        self.assertEqual(restarted.execute(replace(request, arguments={"path": "result.txt", "text": "three"})).status, "denied")

    def test_read_retry_returns_original_observation(self):
        self.create()
        request = self.request("read_file", {"path": "report.md"})
        first = self.local.execute(request)
        first.data["text"] = "caller mutation"
        self.call("update_file", {"path": "report.md", "text": "new"})
        self.assertEqual(self.local.execute(request).data["text"], "first")

    def test_interrupted_actions_are_unknown_and_not_replayed(self):
        request = self.request("create_file", {"path": "pending.txt", "text": "bad"})
        with closing(sqlite3.connect(self.root / "state.sqlite3")) as db, db:
            encoded = json.dumps(asdict(request), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            db.execute("INSERT INTO operations VALUES (?, ?, ?, NULL)", (request.task_id, request.action_id, encoded))
        self.assertEqual(self.local.execute(request).status, "unknown")
        self.assertFalse((self.directory() / "pending.txt").exists())

    def test_io_failure_does_not_overwrite_existing_file(self):
        self.create()
        request = self.request("update_file", {"path": "report.md", "text": "bad"})
        with patch("local_tools.sandbox.os.replace", side_effect=OSError("disk failure")):
            self.assertEqual(self.local.execute(request).status, "unknown")
        self.assertEqual((self.directory() / "report.md").read_text(), "first")
        self.assertFalse(list(self.directory().glob(".c-write-*")))
        self.assertEqual(self.local.execute(request).status, "unknown")

    def test_os_permission_failure_is_not_reported_as_a_policy_denial(self):
        self.create()
        request = self.request("update_file", {"path": "report.md", "text": "bad"})
        with patch("local_tools.sandbox.os.replace", side_effect=PermissionError("filesystem unavailable")):
            self.assertEqual(self.local.execute(request).status, "unknown")
        self.assertEqual((self.directory() / "report.md").read_text(), "first")

    def test_concurrent_create_never_clobbers(self):
        other = FileLocalTools(self.root, ("writer",))
        requests = [self.request("create_file", {"path": "race.txt", "text": text})
                    for text in ("first", "second")]
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(service.execute, request)
                       for service, request in zip((self.local, other), requests)]
            results = [future.result(timeout=10) for future in futures]
        self.assertEqual(sorted(result.status for result in results), ["failed", "succeeded"])
        winner = next(request.arguments["text"] for request, result in zip(requests, results)
                      if result.status == "succeeded")
        self.assertEqual((self.directory() / "race.txt").read_text(), winner)

    def test_evidence_requires_publication_and_survives_restart_and_delete(self):
        ref = self.create()
        with self.assertRaises(PermissionError):
            self.local.read_evidence("task-1", ref.artifact_id)
        run = self.run_record((ref,))
        self.local.publish_run(run)
        self.local.publish_run(run)
        self.call("delete_file", {"path": "report.md"})
        restarted = FileLocalTools(self.root, ("writer",))
        self.assertEqual(restarted.read_evidence("task-1", ref.artifact_id), b"first")
        with self.assertRaises(PermissionError):
            restarted.read_evidence("other-task", ref.artifact_id)

    def test_only_final_artifacts_are_published(self):
        intermediate = self.create("draft.md")
        final = self.create("final.md", "final")
        self.local.publish_run(self.run_record((final,)))
        self.assertEqual(self.local.read_evidence("task-1", final.artifact_id), b"final")
        with self.assertRaises(PermissionError):
            self.local.read_evidence("task-1", intermediate.artifact_id)

    def test_forged_or_unrecorded_artifacts_cannot_be_published(self):
        ref = self.create()
        for run in (replace(self.run_record((ref,)), tool_records=()),
                    self.run_record((replace(ref, owner_agent_id="researcher"),))):
            with self.assertRaises(PermissionError):
                self.local.publish_run(run)
        with self.assertRaises(PermissionError):
            self.local.read_evidence("task-1", ref.artifact_id)

    def test_forged_local_execution_record_is_rejected(self):
        ref = self.create()
        run = self.run_record((ref,))
        forged = replace(run.tool_records[0], result=replace(run.tool_records[0].result, data={"fake": True}))
        with self.assertRaises(PermissionError):
            self.local.publish_run(replace(run, tool_records=(forged,)))

    def test_wrong_task_subtask_and_action_records_are_rejected(self):
        ref = self.create()
        run = self.run_record((ref,))
        record = run.tool_records[0]
        for field, value in (("task_id", "other"), ("subtask_id", "missing"), ("action_id", "wrong")):
            changed = replace(record, request=replace(record.request, **{field: value}))
            with self.subTest(field=field), self.assertRaises((ValueError, PermissionError)):
                self.local.publish_run(replace(run, tool_records=(changed,)))

    def test_publication_is_atomic_and_manifest_cannot_change(self):
        ref = self.create()
        forged = replace(ref, artifact_id="missing")
        with self.assertRaises(PermissionError):
            self.local.publish_run(self.run_record((ref, forged)))
        with self.assertRaises(PermissionError):
            self.local.read_evidence("task-1", ref.artifact_id)
        self.local.publish_run(self.run_record((ref,)))
        with self.assertRaises(PermissionError):
            self.local.publish_run(self.run_record(()))

    def test_partial_task_can_publish_but_running_task_cannot(self):
        ref = self.create()
        with self.assertRaises(ValueError):
            self.local.publish_run(self.run_record((ref,), status="running"))
        self.local.publish_run(self.run_record((ref,), status="partial"))
        self.assertEqual(self.local.read_evidence("task-1", ref.artifact_id), b"first")

    def test_external_workspace_write_is_bound_by_trusted_run(self):
        workspace = self.local.workspace_for("researcher")
        ref = workspace.write_file("download.txt", b"source")
        request = self.request("download", {"source": "example"}, agent="researcher")
        now = datetime.now(timezone.utc)
        result = ToolResult(request.task_id, request.action_id, "succeeded", {}, (ref,))
        self.records.append(ToolRecord(request, result, now, now))
        self.local.publish_run(self.run_record((ref,)))
        self.assertEqual(self.local.read_evidence("task-1", ref.artifact_id), b"source")
        other_request = replace(request, task_id="task-2")
        self.records.append(ToolRecord(other_request, replace(result, task_id="task-2"), now, now))
        with self.assertRaises(PermissionError):
            self.local.publish_run(self.run_record((ref,), task="task-2"))

    def test_commands_fail_explicitly_without_configured_backend(self):
        from local_tools.docker_runner import SandboxUnavailable
        with self.assertRaises(SandboxUnavailable):
            self.local.workspace_for("writer").run_command(("python", "script.py"), 1)

    def test_real_files_integrate_with_existing_comparison_workflow(self):
        from demo.scenarios import COMPARE, DemoAgents, USER, make_case, open_group
        from demo.services import DemoExternalTools, DemoMemory
        from demo.workflow import DemoWorkflow
        from demo.evaluate import DemoEvaluator

        workflow = DemoWorkflow(DemoAgents(), self.local, DemoMemory(), DemoExternalTools())
        group = open_group(workflow)
        update = workflow.start_task(group.conversation_id, USER, COMPARE, "coordinator")
        update = workflow.run_until_blocked(update.task_id, USER)
        self.assertEqual(update.status, "waiting_for_user")
        question, = update.pending_requests
        workflow.submit_reply(HumanReply(question.task_id, question.request_id,
                                        question.conversation_id, USER, "answer", "Linux"))
        update = workflow.run_until_blocked(update.task_id, USER)
        self.assertEqual(update.status, "completed", workflow.get_run(update.task_id))
        run = workflow.get_run(update.task_id)
        self.local.publish_run(run)
        result = DemoEvaluator().evaluate_case(make_case(COMPARE, "linux"), run, self.local.read_evidence)
        self.assertTrue(result.goal_passed, result)
        self.assertEqual((self.directory() / "comparison.md").read_text(),
                         "# 安装要求对比\n\nAlpha: Python 3.11\nBeta: Python 3.12\n")


if __name__ == "__main__":
    unittest.main()
