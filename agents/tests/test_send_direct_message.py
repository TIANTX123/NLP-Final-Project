"""SendDirectMessage：解析、校验、DemoWorkflow 私聊隔离。"""

from __future__ import annotations

import json
import re
import unittest

from contracts import (
    AgentContext,
    Conversation,
    Message,
    Participant,
    SendDirectMessage,
)
from demo.services import DemoExternalTools, DemoLocalTools, DemoMemory
from demo.workflow import DemoWorkflow

from agents.llm_client import FakeLLM
from agents.parse import parse_decision
from agents.roles import get_agent_specs
from agents.service import DeepSeekAgentService, validate_decision


def _first_field(blob: str, key: str) -> str | None:
    match = re.search(rf'"{key}":\s*"([^"]*)"', blob)
    return match.group(1) if match else None


class SendDirectMessageUnitTests(unittest.TestCase):
    def test_parse_and_chat_validate(self) -> None:
        decision = parse_decision(
            json.dumps(
                {
                    "action": "send_direct_message",
                    "human_id": "user",
                    "text": "请在私聊确认范围：Linux。",
                },
                ensure_ascii=False,
            )
        )
        self.assertIsInstance(decision, SendDirectMessage)
        context = AgentContext(
            None,
            None,
            "researcher",
            None,
            (),
            (
                Conversation(
                    "g1",
                    "group",
                    (
                        Participant("user", "human"),
                        Participant("researcher", "agent"),
                    ),
                ),
            ),
            (Message("m1", "g1", "user", "hi"),),
            get_agent_specs(),
            (),
            (),
            (),
            (),
            (),
        )
        validate_decision(context, decision)

    def test_fake_decide_returns_direct(self) -> None:
        payload = {
            "action": "send_direct_message",
            "human_id": "user",
            "text": "私聊确认：只要 Linux。",
        }
        service = DeepSeekAgentService(llm=FakeLLM([json.dumps(payload, ensure_ascii=False)]))
        context = AgentContext(
            None,
            None,
            "researcher",
            None,
            (),
            (
                Conversation(
                    "g1",
                    "group",
                    (
                        Participant("user", "human"),
                        Participant("researcher", "agent"),
                    ),
                ),
            ),
            (),
            get_agent_specs(),
            (),
            (),
            (),
            (),
            (),
        )
        decision = service.decide(context)
        self.assertEqual(decision, SendDirectMessage("user", "私聊确认：只要 Linux。"))


class SendDirectMessageWorkflowTests(unittest.TestCase):
    def test_direct_message_not_visible_in_group(self) -> None:
        class DirectFirstLLM:
            def chat(self, messages):
                user = messages[-1]["content"]
                agent_id = _first_field(user, "agent_id") or "coordinator"
                # active_subtask 块
                if '"active_subtask": null' in user or '"active_subtask":null' in user:
                    status = None
                    subtask_id = None
                else:
                    block = user.split('"active_subtask":', 1)[-1][:900]
                    status = _first_field(block, "status")
                    subtask_id = _first_field(block, "subtask_id")

                if status == "proposed" and subtask_id:
                    return json.dumps(
                        {
                            "action": "respond_to_delegation",
                            "subtask_id": subtask_id,
                            "response": "accept",
                            "note": "先私聊确认",
                        },
                        ensure_ascii=False,
                    )
                if agent_id == "coordinator":
                    return json.dumps(
                        {
                            "action": "delegate",
                            "assignee_id": "researcher",
                            "goal": "私聊确认报告范围后简短汇报",
                        },
                        ensure_ascii=False,
                    )
                if agent_id == "researcher":
                    # 已发过私聊则结束，避免空转
                    if "请确认只要 Linux" in user:
                        return json.dumps(
                            {
                                "action": "finish",
                                "outcome": "partial",
                                "summary": "已私聊确认范围",
                                "artifacts": [],
                            },
                            ensure_ascii=False,
                        )
                    return json.dumps(
                        {
                            "action": "send_direct_message",
                            "human_id": "user",
                            "text": "私聊：请确认只要 Linux。",
                        },
                        ensure_ascii=False,
                    )
                return json.dumps(
                    {
                        "action": "finish",
                        "outcome": "partial",
                        "summary": "非目标角色",
                        "artifacts": [],
                    },
                    ensure_ascii=False,
                )

        agents = DeepSeekAgentService(llm=DirectFirstLLM(), max_retries=0)
        workflow = DemoWorkflow(agents, DemoLocalTools(), DemoMemory(), DemoExternalTools())
        participants = (
            Participant("user", "human"),
            Participant("coordinator", "agent"),
            Participant("researcher", "agent"),
            Participant("writer", "agent"),
        )
        group = workflow.open_conversation("user", "group", participants)
        update = workflow.start_task(
            group.conversation_id,
            "user",
            "researcher 须先私聊用户确认范围",
            "coordinator",
        )
        update = workflow.run_until_blocked(update.task_id, "user")

        decisions = [row["decision"] for row in agents.decision_trace if row.get("ok")]
        self.assertIn("SendDirectMessage", decisions)

        direct = workflow.direct_conversation("user", "researcher")
        direct_texts = [m.text for m in workflow.read_messages(direct.conversation_id, "user")]
        self.assertTrue(any("私聊" in text for text in direct_texts))

        group_texts = [m.text for m in workflow.read_messages(group.conversation_id, "writer")]
        self.assertFalse(
            any("请确认只要 Linux" in text for text in group_texts),
            "私聊内容不应出现在其他 Agent 可见的群聊消息中",
        )


if __name__ == "__main__":
    unittest.main()
