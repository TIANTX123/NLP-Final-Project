"""FakeLLM 下的 decide / guards / 回退测试。"""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone

from contracts import (
    AgentContext,
    ArtifactRef,
    AskHuman,
    CallTool,
    Conversation,
    Delegate,
    Finish,
    Message,
    Participant,
    RespondToDelegation,
    SendMessage,
    Subtask,
    ToolRecord,
    ToolRequest,
    ToolResult,
    ToolSpec,
)

from agents.llm_client import FakeLLM
from agents.roles import get_agent_specs
from agents.service import (
    DeepSeekAgentService,
    DecisionValidationError,
    is_chat_context,
    validate_decision,
)


def now() -> datetime:
    return datetime.now(timezone.utc)


def make_tool(name: str, *fields: str) -> ToolSpec:
    return ToolSpec(
        name,
        name,
        {"properties": {key: {"type": "string"} for key in fields}, "required": list(fields)},
        False,
    )


def base_context(**overrides) -> AgentContext:
    agents = get_agent_specs()
    data = dict(
        task_id=None,
        goal=None,
        agent_id="coordinator",
        active_subtask=None,
        artifacts=(),
        conversations=(
            Conversation(
                "g1",
                "group",
                (
                    Participant("user", "human"),
                    Participant("coordinator", "agent"),
                    Participant("researcher", "agent"),
                    Participant("writer", "agent"),
                ),
            ),
        ),
        visible_messages=(Message("m1", "g1", "user", "hello"),),
        collaborators=agents,
        tools=(make_tool("read_file", "path"), make_tool("create_file", "path", "text")),
        subtasks=(),
        tool_records=(),
        human_replies=(),
        memories=(),
    )
    data.update(overrides)
    return AgentContext(**data)


class ChatGuardTests(unittest.TestCase):
    def test_full_chat_predicate(self) -> None:
        self.assertTrue(is_chat_context(base_context()))
        self.assertFalse(
            is_chat_context(base_context(task_id="t1", goal="do", active_subtask=None))
        )

    def test_chat_rejects_delegate(self) -> None:
        context = base_context()
        with self.assertRaises(DecisionValidationError):
            validate_decision(context, Delegate("writer", "写报告"))

    def test_incomplete_task_not_treated_as_chat(self) -> None:
        context = base_context(task_id="t1", goal="比较安装要求", active_subtask=None)
        self.assertFalse(is_chat_context(context))
        with self.assertRaises(DecisionValidationError):
            validate_decision(context, Delegate("writer", "写报告"))


class NegotiationGuardTests(unittest.TestCase):
    def test_proposed_requires_respond(self) -> None:
        step = Subtask("s1", "t1", "root", "coordinator", "writer", "写报告", (), "proposed")
        context = base_context(
            task_id="t1",
            goal="goal",
            agent_id="writer",
            active_subtask=step,
            subtasks=(step,),
        )
        with self.assertRaises(DecisionValidationError):
            validate_decision(context, CallTool("read_file", {"path": "a.txt"}))
        validate_decision(
            context, RespondToDelegation("s1", "request_changes", note="need research first")
        )


class ToolGuardTests(unittest.TestCase):
    def test_unknown_tool_and_bad_args(self) -> None:
        step = Subtask("s1", "t1", None, "user", "writer", "写", (), "running")
        context = base_context(
            task_id="t1", goal="g", agent_id="writer", active_subtask=step, subtasks=(step,)
        )
        with self.assertRaises(DecisionValidationError):
            validate_decision(context, CallTool("search", {"q": "x"}))
        with self.assertRaises(DecisionValidationError):
            validate_decision(context, CallTool("read_file", {"path": 123}))  # type: ignore[dict-item]
        with self.assertRaises(DecisionValidationError):
            validate_decision(context, CallTool("read_file", {}))
        validate_decision(context, CallTool("read_file", {"path": "a.txt"}))

    def test_delegate_unknown_assignee(self) -> None:
        step = Subtask("s1", "t1", None, "user", "coordinator", "root", (), "running")
        context = base_context(
            task_id="t1", goal="g", agent_id="coordinator", active_subtask=step, subtasks=(step,)
        )
        with self.assertRaises(DecisionValidationError):
            validate_decision(context, Delegate("hacker", "do evil"))

    def test_revises_subtask_id_must_be_changes_requested(self) -> None:
        root = Subtask("root", "t1", None, "user", "coordinator", "root goal", (), "running")
        child = Subtask(
            "c1", "t1", "root", "coordinator", "writer", "写报告", (), "proposed"
        )
        context = base_context(
            task_id="t1",
            goal="g",
            agent_id="coordinator",
            active_subtask=root,
            subtasks=(root, child),
        )
        with self.assertRaises(DecisionValidationError):
            validate_decision(
                context,
                Delegate("writer", "改写报告", revises_subtask_id="c1"),
            )

    def test_revises_subtask_id_ok_when_changes_requested(self) -> None:
        root = Subtask("root", "t1", None, "user", "coordinator", "root goal", (), "running")
        child = Subtask(
            "c1",
            "t1",
            "root",
            "coordinator",
            "writer",
            "写报告",
            ("dep1",),
            "changes_requested",
        )
        context = base_context(
            task_id="t1",
            goal="g",
            agent_id="coordinator",
            active_subtask=root,
            subtasks=(root, child, Subtask("dep1", "t1", "root", "coordinator", "researcher",
                       "前置工作", (), "completed")),
        )
        validate_decision(
            context,
            Delegate(
                "writer",
                "按反馈改写报告",
                depends_on=("dep1",),
                revises_subtask_id="c1",
            ),
        )
        with self.assertRaises(DecisionValidationError):
            validate_decision(
                context,
                Delegate(
                    "writer",
                    "依赖不一致",
                    depends_on=(),
                    revises_subtask_id="c1",
                ),
            )


class FinishEvidenceTests(unittest.TestCase):
    def test_plain_text_finish_ok(self) -> None:
        step = Subtask("s1", "t1", None, "user", "writer", "回答问题", (), "running")
        context = base_context(
            task_id="t1", goal="g", agent_id="writer", active_subtask=step, subtasks=(step,)
        )
        validate_decision(context, Finish("completed", "Python 使用缩进表示代码块。"))

    def test_side_effect_claim_needs_evidence(self) -> None:
        step = Subtask("s1", "t1", None, "user", "writer", "写文件", (), "running")
        context = base_context(
            task_id="t1", goal="g", agent_id="writer", active_subtask=step, subtasks=(step,)
        )
        with self.assertRaises(DecisionValidationError):
            validate_decision(context, Finish("completed", "已创建 report.md"))

        artifact = ArtifactRef("a1", "writer", "report.md", "text/markdown")
        request = ToolRequest("t1", "s1", "act1", "writer", "create_file", {"path": "report.md"})
        result = ToolResult("t1", "act1", "succeeded", {}, (artifact,))
        context2 = base_context(
            task_id="t1",
            goal="g",
            agent_id="writer",
            active_subtask=step,
            subtasks=(step,),
            artifacts=(artifact,),
            tool_records=(ToolRecord(request, result, now(), now()),),
        )
        validate_decision(
            context2, Finish("completed", "已创建 report.md", (artifact,))
        )

    def test_forged_artifact_rejected(self) -> None:
        step = Subtask("s1", "t1", None, "user", "writer", "写文件", (), "running")
        context = base_context(
            task_id="t1", goal="g", agent_id="writer", active_subtask=step, subtasks=(step,)
        )
        fake = ArtifactRef("forged", "writer", "x.md", "text/markdown")
        with self.assertRaises(DecisionValidationError):
            validate_decision(context, Finish("completed", "done", (fake,)))


class ServiceFallbackTests(unittest.TestCase):
    def test_chat_fallback_on_bad_json(self) -> None:
        fake = FakeLLM(responses=["not-json", "still-bad", "nope"])
        service = DeepSeekAgentService(llm=fake, max_retries=2)
        decision = service.decide(base_context())
        self.assertIsInstance(decision, SendMessage)
        self.assertTrue(any(not row["ok"] for row in service.decision_trace))

    def test_proposed_fallback_request_changes_not_accept(self) -> None:
        fake = FakeLLM(responses=["{}", "{}", "{}"])
        service = DeepSeekAgentService(llm=fake, max_retries=2)
        step = Subtask("s1", "t1", "root", "coordinator", "researcher", "检索", (), "proposed")
        context = base_context(
            task_id="t1",
            goal="g",
            agent_id="researcher",
            active_subtask=step,
            subtasks=(step,),
        )
        decision = service.decide(context)
        self.assertIsInstance(decision, RespondToDelegation)
        assert isinstance(decision, RespondToDelegation)
        self.assertEqual(decision.response, "request_changes")
        self.assertIn("Unable to evaluate", decision.note)

    def test_successful_decide_with_fake(self) -> None:
        payload = {
            "action": "send_message",
            "conversation_id": "g1",
            "text": "coordinator已收到。",
        }
        service = DeepSeekAgentService(llm=FakeLLM([json.dumps(payload)]), max_retries=0)
        decision = service.decide(base_context())
        self.assertEqual(decision, SendMessage("g1", "coordinator已收到。"))

    def test_worker_can_delegate(self) -> None:
        step = Subtask("s1", "t1", "root", "coordinator", "writer", "写摘要", (), "running")
        payload = {
            "action": "delegate",
            "assignee_id": "researcher",
            "goal": "检索安装要求",
        }
        service = DeepSeekAgentService(llm=FakeLLM([json.dumps(payload, ensure_ascii=False)]))
        context = base_context(
            task_id="t1",
            goal="比较安装要求",
            agent_id="writer",
            active_subtask=step,
            subtasks=(step,),
        )
        decision = service.decide(context)
        self.assertIsInstance(decision, Delegate)
        assert isinstance(decision, Delegate)
        self.assertEqual(decision.assignee_id, "researcher")


if __name__ == "__main__":
    unittest.main()
