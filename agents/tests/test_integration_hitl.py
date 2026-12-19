"""FakeLLM + DemoWorkflow：无 API 验证 writer 主动委派与 HITL 续跑编排。"""

from __future__ import annotations

import json
import re
import unittest

from contracts import HumanReply, Participant
from demo.services import DemoExternalTools, DemoLocalTools, DemoMemory
from demo.workflow import DemoWorkflow

from agents.service import DeepSeekAgentService


def j(action: str, **fields) -> str:
    return json.dumps({"action": action, **fields}, ensure_ascii=False)


def _field(blob: str, key: str) -> str | None:
    match = re.search(rf'"{key}":\s*"([^"]*)"', blob)
    return match.group(1) if match else None


class ScriptedLLM:
    """按 AgentContext JSON 片段返回合法决策，覆盖 worker Delegate + AskHuman。"""

    def chat(self, messages):
        user = messages[-1]["content"]
        agent_id = _field(user, "agent_id") or "coordinator"
        status = None
        active = None
        if '"active_subtask": null' in user or '"active_subtask":null' in user:
            active = None
        else:
            # active_subtask 块内第一个 status / subtask_id
            block = user.split('"active_subtask":', 1)[-1][:800]
            status = _field(block, "status")
            active = _field(block, "subtask_id")

        if status == "proposed" and active:
            return j(
                "respond_to_delegation",
                subtask_id=active,
                response="accept",
                note="接手",
            )

        if agent_id == "coordinator":
            return j("delegate", assignee_id="writer", goal="撰写安装摘要")

        if agent_id == "writer":
            # 若尚无 researcher 子任务则委派；否则结束
            if '"assignee_id": "researcher"' not in user and '"assignee_id":"researcher"' not in user:
                return j("delegate", assignee_id="researcher", goal="检索 Linux 安装要求")
            return j("finish", outcome="completed", summary="写作完成（模拟）", artifacts=[])

        if agent_id == "researcher":
            # 有 human reply 则结束，否则提问
            if '"human_replies": []' in user or '"human_replies":[]' in user:
                conversation_id = _field(user, "conversation_id") or ""
                return j(
                    "ask_human",
                    conversation_id=conversation_id,
                    recipient_id="user",
                    question="确认 Linux？",
                )
            return j("finish", outcome="completed", summary="检索完成（模拟）", artifacts=[])

        return j("finish", outcome="failed", summary="unexpected agent")


class IntegrationHitlTests(unittest.TestCase):
    def test_writer_delegates_researcher_then_hitl(self) -> None:
        agents = DeepSeekAgentService(llm=ScriptedLLM(), max_retries=0)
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
            "由 writer 主导写摘要",
            "coordinator",
        )

        for _ in range(8):
            update = workflow.run_until_blocked(update.task_id, "user")
            if update.status in {"completed", "partial", "failed"}:
                break
            if not update.pending_requests:
                break
            for question in update.pending_requests:
                kind = "approve" if question.kind == "approval" else "answer"
                workflow.submit_reply(
                    HumanReply(
                        question.task_id,
                        question.request_id,
                        question.conversation_id,
                        question.recipient_id,
                        kind,  # type: ignore[arg-type]
                        None if kind == "approve" else "Linux",
                    )
                )

        run = workflow.get_run(update.task_id)
        worker_edges = [
            (s.delegator_id, s.assignee_id)
            for s in run.subtasks
            if s.delegator_id == "writer" and s.assignee_id == "researcher"
        ]
        self.assertTrue(worker_edges, "应出现 writer->researcher 委派")
        decisions = [row["decision"] for row in agents.decision_trace if row.get("ok")]
        self.assertIn("Delegate", decisions)
        self.assertIn("RespondToDelegation", decisions)
        self.assertIn("AskHuman", decisions)


if __name__ == "__main__":
    unittest.main()
