"""连接真实A/C的边界检查；只替换测试中的决策来源，不调用付费模型。"""

from dataclasses import replace
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

from agents.llm_client import LLMError
from agents.service import DeepSeekAgentService
from contracts import (AgentSpec, AskHuman, CallTool, Delegate, Finish, HumanReply,
                       Participant, RespondToDelegation, SendMessage)
from external_tools.service import _http_get
from local_tools.services import create_services
from workflow.bootstrap import RuntimeExternalTools
from workflow.engine import create_workflow
from workflow.runtime import FINISHED_TASKS


class TestAgents:
    def __init__(self, decide):
        self.callback = decide

    def list_agents(self):
        return tuple(AgentSpec(name, name, ()) for name in ("lead", "writer", "reviewer"))

    def decide(self, context):
        return self.callback(context)


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.services = create_services(Path(self.temp.name), ("lead", "writer", "reviewer"))

    def workflow(self, callback):
        workflow = create_workflow(TestAgents(callback), self.services.local_tools,
                                   self.services.memory, RuntimeExternalTools())
        group = workflow.open_conversation("user", "group", (Participant("user", "human"),
            *(Participant(name, "agent") for name in ("lead", "writer", "reviewer"))))
        return workflow, group.conversation_id

    def finish(self, workflow, update):
        for _ in range(10):
            update = workflow.run_until_blocked(update.task_id, "user")
            if update.status in FINISHED_TASKS or update.pending_requests:
                return update
        self.fail("任务没有在预算内结束。")

    def test_handoff_receiver_sees_exact_reference_and_publication(self):
        seen = []
        def decide(context):
            step = context.active_subtask
            if step.status == "proposed":
                return RespondToDelegation(step.subtask_id, "accept")
            if context.agent_id == "lead":
                if not any(item.parent_subtask_id == step.subtask_id for item in context.subtasks):
                    return Delegate("writer", "撰写并交给reviewer")
                if not any(item.assignee_id == "reviewer" for item in context.subtasks):
                    return Delegate("reviewer", "检查收到的文件")
                refs = tuple(ref for item in context.subtasks if item.assignee_id == "reviewer" for ref in item.artifacts)
                return Finish("completed", "已交付", refs)
            if context.agent_id == "writer":
                if not context.tool_records:
                    return CallTool("create_file", {"path": f"tasks/{context.task_id}/report.md", "text": "真实内容"})
                if len(context.tool_records) == 1:
                    return CallTool("share_artifact", {"artifact_id": context.artifacts[0].artifact_id, "receiver": "reviewer"})
                return Finish("completed", "已交接", context.tool_records[-1].result.artifacts)
            received = next(ref for ref in context.artifacts if ref.owner_agent_id == "reviewer")
            seen.append(received)
            if not context.tool_records:
                return CallTool("read_artifact", {"artifact_id": received.artifact_id})
            self.assertEqual(context.tool_records[-1].result.data["text"], "真实内容")
            return Finish("completed", "已检查", (received,))
        workflow, group = self.workflow(decide)
        update = self.finish(workflow, workflow.start_task(group, "user", "交接文档", "lead"))
        self.assertEqual(update.status, "completed", workflow.get_run(update.task_id))
        self.assertTrue(seen[0].name.startswith("handoffs/"))
        run = workflow.get_run(update.task_id)
        self.assertEqual(self.services.local_tools.read_evidence(run.task_id, run.artifacts[0].artifact_id).decode(), "真实内容")
        self.assertFalse(run.memory_errors)

    def test_approval_uses_frozen_arguments_and_denial_does_not_write(self):
        def decide(context):
            if not context.tool_records:
                return CallTool("create_file", {"path": "approved.txt", "text": "only once"}, "请批准写入")
            return Finish("partial", "操作被拒绝")
        workflow, group = self.workflow(decide)
        update = self.finish(workflow, workflow.start_task(group, "user", "需要授权", "lead"))
        question, = update.pending_requests
        self.assertEqual(question.kind, "approval")
        answer = HumanReply(update.task_id, question.request_id, group, "user", "reject")
        workflow.submit_reply(answer)
        with self.assertRaises(ValueError):
            workflow.submit_reply(answer)
        update = self.finish(workflow, update)
        run = workflow.get_run(update.task_id)
        self.assertEqual(run.tool_records[0].result.status, "denied")
        with self.assertRaises(FileNotFoundError):
            self.services.local_tools.workspace_for("lead")._read_file("approved.txt")

    def test_approval_definition_change_invalidates_permission(self):
        workflow, group = self.workflow(lambda c: CallTool("create_file", {"path": "new.txt", "text": "value"}, "确认"))
        update = self.finish(workflow, workflow.start_task(group, "user", "授权", "lead"))
        question, = update.pending_requests
        original = self.services.local_tools.list_tools
        self.services.local_tools.list_tools = lambda: tuple(replace(item, description="changed") for item in original())
        workflow.submit_reply(HumanReply(update.task_id, question.request_id, group, "user", "approve"))
        self.assertEqual(workflow.get_run(update.task_id).tool_records[0].result.status, "denied")

    def test_private_history_is_not_visible_to_other_agents(self):
        workflow, group = self.workflow(lambda c: Finish("completed", "done"))
        private = workflow.direct_conversation("user", "writer")
        workflow.send_message(private.conversation_id, "user", "private-secret")
        update = workflow.start_task(group, "user", "任务", "lead")
        step = workflow.runs[update.task_id].steps[workflow.runs[update.task_id].root_id]
        context = workflow._context("lead", group, step)
        self.assertNotIn("private-secret", [message.text for message in context.visible_messages])

    def test_real_model_errors_do_not_generate_fallback_success(self):
        class BrokenClient:
            def chat(self, messages):
                raise LLMError("network unavailable")
        workflow, group = self.workflow(lambda c: Finish("completed", "unused"))
        workflow.agents = DeepSeekAgentService(llm=BrokenClient(), max_retries=0, strict=True)
        update = self.finish(workflow, workflow.start_task(group, "user", "任务", "lead"))
        self.assertEqual(update.status, "failed")
        self.assertIn("真实模型决策失败", workflow.get_run(update.task_id).error)

    def test_download_rejects_local_files_and_loopback(self):
        for url in ("file:///C:/Windows/win.ini", "http://127.0.0.1/", "https://user:pass@example.com/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                _http_get(url)

    @unittest.skipUnless(os.name == "nt", "Windows junction check")
    def test_windows_junction_escape_is_denied(self):
        workspace = self.services.local_tools.workspace_for("writer")
        workspace.write_file("init.txt", b"initial")
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_bytes(b"protected")
        junction = workspace._directory / workspace._key / "escape"
        created = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside)], capture_output=True)
        self.assertEqual(created.returncode, 0, created.stderr)
        try:
            with self.assertRaises(PermissionError):
                workspace._read_file("escape/secret.txt")
        finally:
            os.rmdir(junction)
        self.assertEqual((outside / "secret.txt").read_bytes(), b"protected")

    @unittest.skipUnless(os.name == "nt", "Windows hardlink check")
    def test_windows_hardlink_is_denied(self):
        workspace = self.services.local_tools.workspace_for("writer")
        workspace.write_file("init.txt", b"initial")
        source = Path(self.temp.name) / "outside.txt"
        source.write_bytes(b"protected")
        link = workspace._directory / workspace._key / "linked.txt"
        os.link(source, link)
        with self.assertRaises(PermissionError):
            workspace._read_file("linked.txt")
        self.assertEqual(source.read_bytes(), b"protected")


if __name__ == "__main__":
    unittest.main()
