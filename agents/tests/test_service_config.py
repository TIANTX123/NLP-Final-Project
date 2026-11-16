"""配置口与 pack 驱动决策测试。"""

from __future__ import annotations

import json
import unittest

from contracts import AgentContext, Conversation, Participant, SendMessage

from agents.llm_client import FakeLLM
from agents.prompts import COMMON_RULES, build_system_prompt
from agents.roles import RoleConfig, ScenarioPack
from agents.service import DeepSeekAgentService


class ServiceConfigTests(unittest.TestCase):
    def test_configure_agents_updates_list_agents(self) -> None:
        agents = DeepSeekAgentService(llm=FakeLLM(responses=[]))
        self.assertEqual(
            [item.agent_id for item in agents.list_agents()],
            ["coordinator", "researcher", "writer"],
        )
        agents.configure_agents(
            [
                RoleConfig("lead", "Technical Lead", "You are the technical lead of a team."),
                RoleConfig("dev", "Developer", "You are the software developer."),
            ],
            coordinator_id="lead",
            scenario_id="custom_se",
        )
        self.assertEqual([item.agent_id for item in agents.list_agents()], ["lead", "dev"])
        self.assertEqual(agents.get_pack().coordinator_id, "lead")
        self.assertIn("technical lead", agents.get_pack().prompt_for("lead").lower())

    def test_build_system_prompt_uses_pack(self) -> None:
        pack = ScenarioPack.from_roles(
            [RoleConfig("lead", "Technical Lead", "You are the technical lead of a software development team.")],
            coordinator_id="lead",
        )
        text = build_system_prompt("lead", pack)
        self.assertIn("technical lead", text.lower())
        self.assertIn(COMMON_RULES.splitlines()[0], text)

    def test_decide_uses_configured_pack_prompt(self) -> None:
        captured: list[list[dict[str, str]]] = []

        class CaptureLLM:
            def chat(self, messages: list[dict[str, str]]) -> str:
                captured.append(messages)
                chat_id = "g1"
                return json.dumps(
                    {"action": "send_message", "conversation_id": chat_id, "text": "hi"},
                    ensure_ascii=False,
                )

        agents = DeepSeekAgentService(llm=CaptureLLM(), max_retries=0)
        agents.configure_agents(
            [
                RoleConfig("lead", "Lead", "UNIQUE_PROMPT_MARKER_FOR_LEAD"),
                RoleConfig("dev", "Dev", "dev prompt here"),
            ],
            coordinator_id="lead",
        )
        context = AgentContext(
            task_id=None,
            goal=None,
            agent_id="lead",
            active_subtask=None,
            artifacts=(),
            conversations=(
                Conversation(
                    "g1",
                    "group",
                    (Participant("user", "human"), Participant("lead", "agent"), Participant("dev", "agent")),
                ),
            ),
            visible_messages=(),
            collaborators=agents.list_agents(),
            tools=(),
            subtasks=(),
            tool_records=(),
            human_replies=(),
            memories=(),
        )
        decision = agents.decide(context)
        self.assertIsInstance(decision, SendMessage)
        self.assertTrue(captured)
        self.assertIn("UNIQUE_PROMPT_MARKER_FOR_LEAD", captured[0][0]["content"])


if __name__ == "__main__":
    unittest.main()
