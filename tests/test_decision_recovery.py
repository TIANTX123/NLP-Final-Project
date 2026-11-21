"""回归：模型读超时和错误依赖不能未经校验直接导致调度崩溃。"""

from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from agents.llm_client import DeepSeekClient, FakeLLM, LLMError
from agents.service import DeepSeekAgentService, DecisionValidationError, validate_decision
from agents.tests.test_service_guards import base_context
from contracts import Delegate, Finish, RespondToDelegation, Subtask
from tests import test_runtime


class DecisionRecoveryTests(unittest.TestCase):
    def context(self):
        root = Subtask("root", "current", None, "user", "coordinator", "当前任务", (), "running")
        child = Subtask("child", "current", "root", "coordinator", "writer", "开发", (), "failed")
        old = Subtask("previous", "old-task", "root", "coordinator", "writer", "旧任务", (), "completed")
        return base_context(task_id="current", goal="当前任务", active_subtask=root, subtasks=(root, child, old))

    def test_bad_dependencies_rejected_before_scheduler_and_corrected_by_model(self):
        context = self.context()
        for dependency in ("writer", "root", "previous", "missing"):
            with self.assertRaises(DecisionValidationError):
                validate_decision(context, Delegate("writer", "工作", (dependency,)))
        validate_decision(context, Delegate("researcher", "检查", ("child",)))
        fake = FakeLLM([json.dumps({"action": "delegate", "assignee_id": "writer", "goal": "修复", "depends_on": ["writer"]}),
                        json.dumps({"action": "delegate", "assignee_id": "writer", "goal": "修复", "depends_on": []})])
        service = DeepSeekAgentService(llm=fake, max_retries=1, strict=True)
        result = service.decide(context)
        self.assertEqual(result.depends_on, ())
        self.assertEqual(len(fake.calls), 2)
        self.assertIn("depends_on", fake.calls[1][-1]["content"])

    def test_socket_read_timeout_enters_existing_retry(self):
        client = DeepSeekClient("test-key")
        with patch("agents.llm_client.urllib.request.urlopen", side_effect=TimeoutError("read timed out")):
            with self.assertRaises(LLMError):
                client.chat([{"role": "user", "content": "hello"}])
        class OnceTimeout:
            calls = 0
            def chat(self, messages):
                self.calls += 1
                if self.calls == 1:
                    with patch("agents.llm_client.urllib.request.urlopen", side_effect=TimeoutError("read timed out")):
                        return client.chat(messages)
                return json.dumps({"action": "finish", "outcome": "partial", "summary": "需要修复", "artifacts": []})
        source = OnceTimeout()
        result = DeepSeekAgentService(llm=source, max_retries=1, strict=True).decide(self.context())
        self.assertEqual(result.outcome, "partial")
        self.assertEqual(source.calls, 2)

    def test_scheduler_keeps_root_alive_after_invalid_delegation(self):
        case = test_runtime.RuntimeTests();case.setUp()
        try:
            calls = 0
            def decide(context):
                nonlocal calls
                if context.agent_id == "lead":
                    calls += 1
                    if calls == 1:
                        return Delegate("writer", "开发", ("old-task-id",))
                    if calls == 2:
                        return Delegate("writer", "开发")
                    return Finish("completed", "已完成")
                if context.active_subtask.status == "proposed":
                    return RespondToDelegation(context.active_subtask.subtask_id, "accept")
                return Finish("completed", "子任务完成")
            workflow, group = case.workflow(decide)
            update = case.finish(workflow, workflow.start_task(group, "user", "测试恢复", "lead"))
            self.assertEqual(update.status, "completed")
            self.assertTrue(any("调度校验反馈" in msg.text for msg in workflow.get_run(update.task_id).messages))
        finally:
            case.doCleanups()


if __name__ == "__main__":
    unittest.main()
