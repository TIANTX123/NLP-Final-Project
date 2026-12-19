"""老师 Mid_Test scenario_1（软件工程 4 人）冒烟：configure_agents + DemoWorkflow。

在项目根目录 PowerShell：

  python -m agents.smoke_midtest

需要 agents/.env 中已配置 DEEPSEEK_API_KEY。
不读 Mid_Test 目录；角色 prompt 内嵌自老师 01_role_initialization.md。

同场景 Task2（本脚本默认只跑 Task1）：Task1 结束后应调用
`agents.compose_task_outcome_summary(...)`（或 `DeepSeekAgentService.compose_task_outcome_summary`），
把摘要注入新 `goal` 前缀或 memory，再在同一群聊 `start_task`；本冒烟不强制改 A 集成。
"""

from __future__ import annotations

import argparse
import sys

from contracts import Participant
from demo.services import DemoExternalTools, DemoLocalTools, DemoMemory
from demo.workflow import DemoWorkflow

from agents import DeepSeekAgentService, RoleConfig
from agents.llm_client import LLMError
from agents.verify_b import _answer_pending

USER = "user"

# Mid_Test scenario_1_software_engineering · 01_role_initialization.md
SOFTWARE_ROLES = [
    RoleConfig(
        "lead",
        "Technical Lead",
        "You are the technical lead of a software development team. You are responsible for "
        "understanding the user’s goals, shaping the overall technical approach, coordinating "
        "software delivery, and discussing important questions and trade-offs with the user.",
    ),
    RoleConfig(
        "dev",
        "Software Developer",
        "You are the software developer on a software development team. You are responsible for "
        "turning requirements into working software, solving technical problems during development, "
        "and improving the implementation in response to feedback from the team and the user.",
    ),
    RoleConfig(
        "qa",
        "Test Engineer",
        "You are the test engineer on a software development team. You are responsible for examining "
        "the software from the user’s perspective and assessing its quality. Decide how best to "
        "validate it, identify problems, verify improvements, and communicate your assessment to the team.",
    ),
    RoleConfig(
        "release",
        "Release Manager",
        "You are the release manager of a software development team. You are responsible for version "
        "management, delivering runnable software, and preparing release notes so that users can "
        "obtain and use the team’s work. You also support subsequent version updates.",
    ),
]

EXPECTED_IDS = ("lead", "dev", "qa", "release")

DEFAULT_GOAL = (
    "Build a simple meeting room booking system: check availability, book, cancel. "
    "Ask me if anything is unclear; keep the first reply brief."
)


def run_smoke(*, max_hitl: int, goal: str) -> int:
    print("=== Mid_Test scenario_1 冒烟（软件工程 4 人）===\n")
    try:
        agents = DeepSeekAgentService()
        agents.configure_agents(SOFTWARE_ROLES, coordinator_id="lead")
        agents._client()
    except LLMError as exc:
        print(f"无法初始化 DeepSeek：{exc}", file=sys.stderr)
        print("请配置 agents/.env 中的 DEEPSEEK_API_KEY 后重试。", file=sys.stderr)
        return 1

    directory = agents.list_agents()
    roles = [(a.agent_id, a.role) for a in directory]
    print("角色:", roles)

    ids = tuple(a.agent_id for a in directory)
    roles_ok = ids == EXPECTED_IDS
    if not roles_ok:
        print(f"角色名单不符，期望 {EXPECTED_IDS}，实际 {ids}", file=sys.stderr)

    wf = DemoWorkflow(agents, DemoLocalTools(), DemoMemory(), DemoExternalTools())
    participants = (
        Participant(USER, "human"),
        *(Participant(a.agent_id, "agent") for a in directory),
    )
    group = wf.open_conversation(USER, "group", participants)

    wf.send_message(group.conversation_id, USER, "Hello team, please give brief intros.")
    chat_msgs = wf.advance_chat(group.conversation_id, USER)
    print(f"群聊推进消息数: {len(chat_msgs)}")

    upd = wf.start_task(
        group.conversation_id,
        USER,
        goal,
        agents.get_pack().coordinator_id,
    )
    for _ in range(max_hitl + 1):
        upd = wf.run_until_blocked(upd.task_id, USER)
        print(f"任务状态: {upd.status} pending: {len(upd.pending_requests)}")
        if upd.summary:
            print(f"摘要: {upd.summary}")
        if upd.status in {"completed", "partial", "failed", "cancelled"}:
            break
        if not upd.pending_requests:
            break
        _answer_pending(wf, upd, approve=True)

    # 冒烟：角色齐全 + 任务未 failed/cancelled（允许仍在推进或已完成）
    crash = upd.status in {"failed", "cancelled"}
    task_ok = upd.status in {"completed", "partial", "running", "waiting_for_user"}
    passed = roles_ok and not crash

    print(f"\n冒烟判定: {'通过' if passed else '失败'}")
    if not roles_ok:
        print("  - 角色名单不正确")
    if crash:
        print(f"  - 任务异常结束: {upd.status}")
        print("  - 提示: 模型有随机性，可重跑 python -m agents.smoke_midtest")
    if task_ok and not crash:
        print(f"  - 任务状态可接受: {upd.status}")

    return 0 if passed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Mid_Test scenario_1 四人角色冒烟")
    parser.add_argument("--max-hitl", type=int, default=8, help="自动 HITL 最多轮数")
    parser.add_argument("--goal", type=str, default=DEFAULT_GOAL, help="start_task 的 goal 文本")
    args = parser.parse_args(argv)
    return run_smoke(max_hitl=args.max_hitl, goal=args.goal)


if __name__ == "__main__":
    raise SystemExit(main())
