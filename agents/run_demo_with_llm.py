"""轻量联调入口。完整验收请用：python -m agents.verify_b

用法：
  $env:DEEPSEEK_API_KEY="你的key"
  python -m agents.run_demo_with_llm
  python -m agents.run_demo_with_llm --goal "..."

组装：可用 configure_agents 写入角色；建群用 list_agents()；
start_task 用 get_pack().coordinator_id。
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from contracts import Participant
from demo.services import DemoExternalTools, DemoLocalTools, DemoMemory
from demo.workflow import DemoWorkflow

from agents.llm_client import FakeLLM, LLMError
from agents.service import DeepSeekAgentService
from agents.verify_b import _answer_pending


def build_workflow(use_fake: bool) -> tuple[DemoWorkflow, DeepSeekAgentService]:
    if use_fake:
        fake = FakeLLM(
            responses=[
                json.dumps(
                    {
                        "action": "send_message",
                        "conversation_id": "PLACEHOLDER",
                        "text": "fake-agent-ready",
                    },
                    ensure_ascii=False,
                )
            ]
        )
        agents = DeepSeekAgentService(llm=fake)
    else:
        agents = DeepSeekAgentService()
        try:
            agents._client()
        except LLMError as exc:
            print(f"无法初始化 DeepSeek：{exc}", file=sys.stderr)
            print("完整验收: python -m agents.verify_b", file=sys.stderr)
            raise SystemExit(2) from exc

    return DemoWorkflow(agents, DemoLocalTools(), DemoMemory(), DemoExternalTools()), agents


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="用 B 的 AgentService 联调 DemoWorkflow")
    parser.add_argument("--fake", action="store_true", help="使用 FakeLLM 做组装烟雾测试")
    parser.add_argument("--goal", default="", help="启动任务并自动 HITL 续跑")
    parser.add_argument("--max-hitl", type=int, default=8, help="自动答复轮数上限")
    parser.add_argument(
        "--no-auto-hitl",
        action="store_true",
        help="遇到 AskHuman/授权时不自动答复（旧行为）",
    )
    args = parser.parse_args(argv)

    workflow, agents = build_workflow(use_fake=args.fake)
    directory = agents.list_agents()
    print("角色目录:", [(a.agent_id, a.role, a.capabilities) for a in directory])
    print("提示: 一键完整验证请运行 python -m agents.verify_b")

    participants = (
        Participant("user", "human"),
        *(Participant(a.agent_id, "agent") for a in directory),
    )
    group = workflow.open_conversation("user", "group", participants)
    print("已创建群聊:", group.conversation_id)

    if args.fake:
        print("Fake 模式：DemoWorkflow 组装成功。")
        return 0

    workflow.send_message(group.conversation_id, "user", "大家好，请做个简短自我介绍。")
    messages = workflow.advance_chat(group.conversation_id, "user")
    print("聊天推进新增消息数:", len(messages))
    for msg in messages:
        print(f"  [{msg.sender_id}] {msg.text}")

    goal = args.goal.strip()
    if goal:
        coordinator_id = agents.get_pack().coordinator_id
        update = workflow.start_task(group.conversation_id, "user", goal, coordinator_id)
        for _ in range(args.max_hitl + 1):
            update = workflow.run_until_blocked(update.task_id, "user")
            print("任务状态:", update.status, "待处理:", len(update.pending_requests))
            if update.status in {"completed", "partial", "failed", "cancelled"}:
                break
            if not update.pending_requests or args.no_auto_hitl:
                break
            _answer_pending(workflow, update, approve=True)
        print("摘要:", update.summary)
        run = workflow.get_run(update.task_id)
        print("工具:", [row.request.tool_name for row in run.tool_records])
        print(
            "Worker委派:",
            [
                f"{s.delegator_id}->{s.assignee_id}"
                for s in run.subtasks
                if s.delegator_id not in {coordinator_id, "user"}
            ],
        )

    print("决策轨迹条数:", len(agents.decision_trace))
    for row in agents.decision_trace[-30:]:
        print(" ", row)
    return 0


if __name__ == "__main__":
    if os.getcwd() not in sys.path:
        sys.path.insert(0, os.getcwd())
    raise SystemExit(main())
