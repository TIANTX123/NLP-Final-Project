"""Task1 成果摘要与续作提示词规则。"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from contracts import (
    AgentContext,
    ArtifactRef,
    Conversation,
    HumanReply,
    HumanRequest,
    MemoryEntry,
    Message,
    Participant,
    Subtask,
    ToolRecord,
    ToolRequest,
    ToolResult,
)

from agents.outcome_summary import compose_task_outcome_summary
from agents.prompts import COMMON_RULES, looks_like_continuation, serialize_context
from agents.roles import get_agent_specs
from agents.service import DeepSeekAgentService


def now() -> datetime:
    return datetime.now(timezone.utc)


class OutcomeSummaryTests(unittest.TestCase):
    def test_summary_includes_artifacts_and_paths(self) -> None:
        artifact = ArtifactRef("a1", "dev", "booking/app.py", "text/x-python")
        record = ToolRecord(
            ToolRequest(
                "t1",
                "s1",
                "act1",
                "dev",
                "create_file",
                {"path": "booking/data.json", "text": "{}"},
            ),
            ToolResult("t1", "act1", "succeeded", {"path": "booking/data.json"}, (artifact,)),
            now(),
            now(),
        )
        subtask = Subtask(
            "s1",
            "t1",
            None,
            "lead",
            "dev",
            "实现预约与取消",
            (),
            "completed",
            summary="已支持预约与取消",
            artifacts=(artifact,),
        )
        text = compose_task_outcome_summary(
            goal="Build a meeting room booking system",
            task_status="completed",
            finish_summary="会议室预约系统已可运行",
            subtasks=(subtask,),
            artifacts=(artifact,),
            tool_records=(record,),
            human_replies=(
                (
                    HumanRequest(
                        "t1",
                        "s1",
                        "r1",
                        "g1",
                        "user",
                        "clarification",
                        "需要取消功能吗？",
                    ),
                    HumanReply("t1", "r1", "g1", "user", "answer", "需要，并保留取消记录"),
                ),
            ),
        )
        self.assertIn("【Task1 成果摘要】", text)
        self.assertIn("booking/app.py", text)
        self.assertIn("booking/data.json", text)
        self.assertIn("取消记录", text)
        self.assertIn("list_files", text)
        self.assertIn("read_file", text)
        self.assertIn("禁止冷启动重写", text)

    def test_service_method_matches_module(self) -> None:
        svc = DeepSeekAgentService()
        via_svc = svc.compose_task_outcome_summary(
            goal="demo",
            task_status="completed",
            finish_summary="done",
            artifacts=(ArtifactRef("a1", "writer", "slides.html", "text/html"),),
        )
        via_mod = compose_task_outcome_summary(
            goal="demo",
            task_status="completed",
            finish_summary="done",
            artifacts=(ArtifactRef("a1", "writer", "slides.html", "text/html"),),
        )
        self.assertEqual(via_svc, via_mod)
        self.assertIn("slides.html", via_svc)
        self.assertIn("text/html", via_svc)


class PromptContinuityTests(unittest.TestCase):
    def test_common_rules_allow_html_and_continuity(self) -> None:
        self.assertIn(".html", COMMON_RULES)
        self.assertIn("text/html", COMMON_RULES)
        self.assertIn("续作", COMMON_RULES)
        self.assertIn("call_tool", COMMON_RULES)
        self.assertIn("冷启动", COMMON_RULES)
        # 普通文档仍偏好 md/txt
        self.assertIn(".md", COMMON_RULES)
        self.assertIn(".txt", COMMON_RULES)

    def test_looks_like_continuation(self) -> None:
        self.assertTrue(looks_like_continuation("Extend the booking system with a dashboard"))
        self.assertTrue(looks_like_continuation("【Task1 成果摘要】\n使用预约记录"))
        self.assertFalse(looks_like_continuation("Write a short news report about campus AI"))

    def test_serialize_marks_continuation_and_hints(self) -> None:
        agents = get_agent_specs()
        context = AgentContext(
            task_id="t2",
            goal="Extend the meeting room booking system with an interactive dashboard",
            agent_id="lead",
            active_subtask=Subtask(
                "root",
                "t2",
                None,
                "user",
                "lead",
                "Extend with dashboard using booking records",
                (),
                "running",
            ),
            artifacts=(ArtifactRef("a1", "dev", "booking/app.py", "text/x-python"),),
            conversations=(
                Conversation(
                    "g1",
                    "group",
                    (
                        Participant("user", "human"),
                        Participant("coordinator", "agent"),
                    ),
                ),
            ),
            visible_messages=tuple(
                Message(f"m{i}", "g1", "user", f"msg-{i}", "t1") for i in range(25)
            ),
            collaborators=agents,
            tools=(),
            subtasks=(),
            tool_records=(),
            human_replies=(),
            memories=(
                MemoryEntry(
                    "mem1",
                    "lead",
                    "t1",
                    "Task1 成果摘要：代码在 booking/app.py，数据 booking/data.json",
                ),
                MemoryEntry("mem2", "lead", "t1", "一般协作经验"),
            ),
        )
        payload = serialize_context(context)
        self.assertTrue(payload["continuation"])
        self.assertTrue(payload["continuity_hints"])
        self.assertEqual(len(payload["visible_messages"]), 25)
        # 含路径的 memory 应排在前面
        self.assertIn("booking/app.py", payload["memories"][0]["lesson"])


if __name__ == "__main__":
    unittest.main()
