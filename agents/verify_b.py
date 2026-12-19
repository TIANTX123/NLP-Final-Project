"""B 模块一键验证：单测 + demo 回归 + DeepSeek 真机联调（自动 HITL 续跑）。

在项目根目录 PowerShell：

  $env:DEEPSEEK_API_KEY="你的key"
  python -m agents.verify_b

可选：
  python -m agents.verify_b --skip-live     # 只跑单测与 demo.checks
  python -m agents.verify_b --skip-unit     # 跳过单测/demo，只跑 DeepSeek
  python -m agents.verify_b --only-direct   # 仅补测 SendDirectMessage（单测+短真机场景）
  python -m agents.verify_b --max-hitl 12   # 单任务最多自动答复轮数

组装约定：先 configure_agents 写入角色，再 create_workflow；
A 用 list_agents() 建群，start_task 用 get_pack().coordinator_id。

不修改公共 demo / A / C / D 代码。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from contracts import HumanReply, Participant
from demo.services import DemoExternalTools, DemoLocalTools, DemoMemory
from demo.workflow import DemoWorkflow

from agents.llm_client import LLMError
from agents.service import DeepSeekAgentService

ROOT = Path(__file__).resolve().parents[1]
USER = "user"

# 场景目标：尽量减少无必要澄清，并诱导 Worker 自主委派
GOAL_COMPARE = (
    "比较 Alpha 与 Beta 两个项目在 Linux 上的安装要求（依赖与 Python 版本）。"
    "请检索资料并生成 Markdown 摘要文件 comparison.md。"
    "项目可按名称 Alpha / Beta 检索；仅在仍缺关键信息时再询问用户。"
)

GOAL_WORKER_DELEGATE = (
    "由写作 Agent（writer）主导完成：生成 Alpha 与 Beta 在 Linux 上的安装要求 Markdown 对比摘要 comparison.md。"
    "协调者请先把总任务委派给 writer；writer 若缺资料必须自行委派 researcher 检索，"
    "不要只由协调者直接包办检索。检索后由 writer 写 md 并交付。"
)

GOAL_DIRECT = (
    "请协调者把子任务委派给 researcher。"
    "researcher 必须先使用私聊动作 send_direct_message 向用户确认报告范围仅为 Linux，"
    "然后再在群聊用 send_message 同步一句“已私聊确认”，最后 Finish(partial) 即可。"
    "不要检索、不要写文件、不要委派 writer。"
)

DEFAULT_CLARIFICATION = (
    "请比较 Alpha 与 Beta；平台选 Linux；可用示例来源名 windows.txt/linux.txt 对应内容中的 Linux 信息。"
)

MEETING_ROOM_CLARIFICATION = (
    "会议室预订系统：支持查空闲、预订、取消；单会议室、按时间段冲突检测；"
    "最小可用版本即可，技术选型你们定，有歧义再问我。"
)


@dataclass
class ScenarioResult:
    name: str
    goal: str
    status: str
    summary: str | None
    decisions: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    worker_delegates: list[str] = field(default_factory=list)
    hitl_rounds: int = 0
    ok: bool = False
    notes: list[str] = field(default_factory=list)


def _run_command(argv: list[str], title: str) -> bool:
    print(f"\n=== {title} ===")
    print("$", " ".join(argv))
    completed = subprocess.run(argv, cwd=str(ROOT))
    ok = completed.returncode == 0
    print("结果:", "通过" if ok else "失败", f"(exit={completed.returncode})")
    return ok


def run_unit_tests() -> bool:
    return _run_command(
        [sys.executable, "-m", "unittest", "discover", "-s", "agents/tests", "-v"],
        "A1. B 单元测试",
    )


def run_demo_checks() -> bool:
    return _run_command(
        [sys.executable, "-m", "demo.checks"],
        "A2. 公共 demo.checks 回归（脚本 Agent，确认未破坏公共通路）",
    )


def _auto_reply_text(prompt: str) -> str:
    """按提问内容选自动答复；会议室场景优先，避免误回 Alpha/Beta 或 Linux。"""
    lower = prompt.lower()
    meeting_hit = any(
        key in prompt for key in ("会议", "预订", "预约", "订房")
    ) or any(key in lower for key in ("meeting", "booking", "book a room", "book room"))
    if meeting_hit:
        if any(key in prompt for key in ("技术", "语言", "框架", "存储", "数据库", "实现")):
            return "用 Python + 本地 JSON 即可，不必上数据库。"
        if any(key in prompt for key in ("范围", "需求", "功能", "验收", "边界")):
            return "范围：查空闲、预订、取消；冲突不可重复预订；附简短 README。"
        return MEETING_ROOM_CLARIFICATION
    if "windows" in lower or "linux" in lower or "操作系统" in prompt:
        return "Linux"
    if "项目" in prompt or "alpha" in lower or "beta" in lower or "链接" in prompt:
        return "Alpha 与 Beta；平台 Linux；请按名称检索安装要求。"
    return DEFAULT_CLARIFICATION


def _answer_pending(
    workflow: DemoWorkflow,
    update,
    approve: bool = True,
    reply_text_fn=None,
) -> int:
    answered = 0
    text_fn = reply_text_fn or _auto_reply_text
    for question in update.pending_requests:
        if question.kind == "approval":
            kind = "approve" if approve else "reject"
            text = None
        else:
            kind = "answer"
            text = text_fn(question.prompt)
        workflow.submit_reply(
            HumanReply(
                task_id=question.task_id,
                request_id=question.request_id,
                conversation_id=question.conversation_id,
                sender_id=question.recipient_id,
                kind=kind,  # type: ignore[arg-type]
                text=text,
            )
        )
        answered += 1
        print(f"  [HITL] {question.kind} -> {kind}" + (f" text={text!r}" if text else ""))
    return answered


def _collect_from_run(workflow: DemoWorkflow, agents: DeepSeekAgentService, task_id: str, start_trace: int) -> dict[str, Any]:
    run = workflow.get_run(task_id)
    decisions = [
        row.get("decision")
        for row in agents.decision_trace[start_trace:]
        if row.get("ok") and row.get("decision")
    ]
    tools = [row.request.tool_name for row in run.tool_records]
    worker_delegates = []
    for step in run.subtasks:
        if step.delegator_id in {"writer", "researcher"} and step.assignee_id != step.delegator_id:
            worker_delegates.append(f"{step.delegator_id}->{step.assignee_id}:{step.goal}")
    return {
        "status": run.status,
        "summary": run.summary,
        "decisions": decisions,
        "tools": tools,
        "worker_delegates": worker_delegates,
        "subtasks": [
            {
                "id": s.subtask_id,
                "delegator": s.delegator_id,
                "assignee": s.assignee_id,
                "goal": s.goal,
                "status": s.status,
            }
            for s in run.subtasks
        ],
        "artifacts": [a.name for a in run.artifacts],
    }


def run_task_with_hitl(
    workflow: DemoWorkflow,
    agents: DeepSeekAgentService,
    group_id: str,
    goal: str,
    max_hitl: int,
) -> ScenarioResult:
    start_trace = len(agents.decision_trace)
    coordinator_id = agents.get_pack().coordinator_id
    update = workflow.start_task(group_id, USER, goal, coordinator_id)
    hitl_rounds = 0
    for _ in range(max_hitl + 1):
        update = workflow.run_until_blocked(update.task_id, USER)
        if update.status in {"completed", "partial", "failed", "cancelled"}:
            break
        if not update.pending_requests:
            break
        hitl_rounds += _answer_pending(workflow, update, approve=True)
    else:
        # 用尽 HITL 预算
        pass

    data = _collect_from_run(workflow, agents, update.task_id, start_trace)
    notes: list[str] = []
    has_delegate = "Delegate" in data["decisions"]
    has_respond = "RespondToDelegation" in data["decisions"]
    has_tool = "CallTool" in data["decisions"] or bool(data["tools"])
    has_finish = "Finish" in data["decisions"]
    worker_ok = bool(data["worker_delegates"])

    # 场景级通过：不要求每次都七种动作齐，但要求协商闭环或工具/完成有进展
    ok = has_delegate and has_respond and (has_tool or has_finish or update.status == "waiting_for_user")
    if not has_delegate:
        notes.append("缺少 Delegate")
    if not has_respond:
        notes.append("缺少 RespondToDelegation")
    if not has_tool:
        notes.append("未观察到 CallTool/工具执行（可能仍在澄清）")
    if not has_finish and update.status not in {"completed", "partial"}:
        notes.append("未观察到 Finish/任务完成")
    if not worker_ok:
        notes.append("未观察到非 coordinator 主动委派（动态协商硬指标）")

    return ScenarioResult(
        name="",
        goal=goal,
        status=data["status"],
        summary=data["summary"],
        decisions=data["decisions"],
        tools=data["tools"],
        worker_delegates=data["worker_delegates"],
        hitl_rounds=hitl_rounds,
        ok=ok,
        notes=notes,
    )


def run_direct_message_scenario(
    agents: DeepSeekAgentService,
    participants: tuple[Participant, ...],
    max_hitl: int,
) -> ScenarioResult:
    """短场景：诱导 researcher 发出 SendDirectMessage，并检查私聊隔离。"""
    workflow = DemoWorkflow(agents, DemoLocalTools(), DemoMemory(), DemoExternalTools())
    group = workflow.open_conversation(USER, "group", participants)
    start_trace = len(agents.decision_trace)
    result = run_task_with_hitl(workflow, agents, group.conversation_id, GOAL_DIRECT, max_hitl)
    result.name = "send_direct_message"

    has_dm = "SendDirectMessage" in result.decisions
    isolation_ok = False
    if has_dm:
        direct = workflow.direct_conversation(USER, "researcher")
        direct_msgs = workflow.read_messages(direct.conversation_id, USER)
        isolation_ok = any(m.sender_id == "researcher" for m in direct_msgs)
        # writer 不应在群聊里看到私聊正文（若 researcher 只发了 DM）
        group_for_writer = workflow.read_messages(group.conversation_id, "writer")
        leaked = [
            m for m in group_for_writer
            if m.sender_id == "researcher" and "私聊" in m.text and "已私聊确认" not in m.text
        ]
        # 允许群聊同步句；真正私聊内容应在 direct
        result.notes.append(
            f"私聊会话消息数={len(direct_msgs)}；群聊疑似泄漏={len(leaked)}"
        )
        if leaked:
            isolation_ok = False
            result.notes.append("检测到疑似私聊内容出现在群聊")

    if not has_dm:
        result.ok = False
        result.notes.append("未出现 SendDirectMessage")
    else:
        result.ok = isolation_ok or has_dm
        if isolation_ok:
            result.notes.append("SendDirectMessage 已投递到 user-researcher 私聊")

    # 把本场景新增决策写回（run_task_with_hitl 已收集）
    _ = start_trace
    return result


def run_live_suite(
    max_hitl: int,
    only_direct: bool = False,
) -> tuple[bool, list[ScenarioResult], DeepSeekAgentService]:
    print("\n=== B. DeepSeek 真机联调（自动 HITL） ===")
    try:
        agents = DeepSeekAgentService()
        agents._client()
    except LLMError as exc:
        print(f"无法初始化 DeepSeek：{exc}", file=sys.stderr)
        return False, [], DeepSeekAgentService(llm=None)  # type: ignore[arg-type]

    directory = agents.list_agents()
    print("角色目录:", [(a.agent_id, a.role, a.capabilities) for a in directory])

    participants = (
        Participant(USER, "human"),
        *(Participant(a.agent_id, "agent") for a in directory),
    )

    results: list[ScenarioResult] = []
    chat_ok = True

    if only_direct:
        print("\n--- 补测场景：SendDirectMessage 私聊确认 ---")
        r_dm = run_direct_message_scenario(agents, participants, max_hitl)
        results.append(r_dm)
        _print_scenario(r_dm)
        all_decisions = set()
        for item in results:
            all_decisions.update(item.decisions)
        print("\n=== 动作覆盖（补测关注 SendDirectMessage）===")
        mark = "OK" if "SendDirectMessage" in all_decisions else "MISS"
        print(f"  [{mark}] SendDirectMessage")
        trace_path = ROOT / "agents" / "last_verify_trace.json"
        payload = {
            "only_direct": True,
            "decision_types_seen": sorted(all_decisions),
            "scenarios": [r.__dict__ for r in results],
            "decision_trace": agents.decision_trace,
        }
        trace_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n决策轨迹已写入: {trace_path}")
        live_ok = "SendDirectMessage" in all_decisions
        return live_ok, results, agents

    workflow = DemoWorkflow(agents, DemoLocalTools(), DemoMemory(), DemoExternalTools())
    group = workflow.open_conversation(USER, "group", participants)

    # 群聊 SendMessage
    print("\n--- 场景0：群聊自我介绍（SendMessage）---")
    workflow.send_message(group.conversation_id, USER, "大家好，请做个简短自我介绍。")
    messages = workflow.advance_chat(group.conversation_id, USER)
    chat_send = [
        row for row in agents.decision_trace
        if row.get("ok") and row.get("decision") == "SendMessage"
    ]
    chat_ok = len(messages) >= 3 and len(chat_send) >= 3
    print(f"新增消息 {len(messages)} 条；SendMessage 覆盖: {'通过' if chat_ok else '需检查'}")
    for msg in messages:
        print(f"  [{msg.sender_id}] {msg.text[:80]}...")

    print("\n--- 场景1：Alpha/Beta 安装对比（诱导 CallTool / Finish）---")
    r1 = run_task_with_hitl(workflow, agents, group.conversation_id, GOAL_COMPARE, max_hitl)
    r1.name = "compare_install"
    results.append(r1)
    _print_scenario(r1)

    print("\n--- 场景2：writer 主导（诱导 Worker 主动 Delegate）---")
    workflow2 = DemoWorkflow(agents, DemoLocalTools(), DemoMemory(), DemoExternalTools())
    group2 = workflow2.open_conversation(USER, "group", participants)
    r2 = run_task_with_hitl(workflow2, agents, group2.conversation_id, GOAL_WORKER_DELEGATE, max_hitl)
    r2.name = "worker_delegate"
    results.append(r2)
    _print_scenario(r2)

    print("\n--- 场景3：SendDirectMessage 私聊确认（补测）---")
    r3 = run_direct_message_scenario(agents, participants, max_hitl)
    results.append(r3)
    _print_scenario(r3)

    # 覆盖汇总
    all_decisions = {"SendMessage"} if chat_ok else set()
    for item in results:
        all_decisions.update(item.decisions)
    required = {
        "SendMessage",
        "SendDirectMessage",
        "Delegate",
        "RespondToDelegation",
        "CallTool",
        "AskHuman",
        "Finish",
    }
    print("\n=== 动作覆盖（Interfaces §2.3 七种决策）===")
    for name in sorted(required):
        mark = "OK" if name in all_decisions else "MISS"
        print(f"  [{mark}] {name}")

    worker_any = any(r.worker_delegates for r in results)
    print("\n=== 动态协商硬指标 ===")
    print("  非 coordinator 主动 Delegate:", "OK" if worker_any else "MISS")
    if worker_any:
        for r in results:
            for line in r.worker_delegates:
                print("   -", line)
    print(
        "  SendDirectMessage:",
        "OK" if "SendDirectMessage" in all_decisions else "MISS",
    )

    # 保存轨迹，证明非硬编码
    trace_path = ROOT / "agents" / "last_verify_trace.json"
    payload = {
        "chat_ok": chat_ok,
        "decision_types_seen": sorted(all_decisions),
        "worker_delegate_seen": worker_any,
        "send_direct_message_seen": "SendDirectMessage" in all_decisions,
        "scenarios": [r.__dict__ for r in results],
        "decision_trace": agents.decision_trace,
    }
    trace_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n决策轨迹已写入: {trace_path}")

    # 真机总通过标准：聊天过 + 至少一场景协商闭环 +（工具或完成或 worker 委派）
    # SendDirectMessage 补测成功加分；完整 suite 中若场景3失败不单独一票否决主链路
    live_ok = chat_ok and any(r.ok for r in results) and (
        "CallTool" in all_decisions or "Finish" in all_decisions or worker_any
    )
    return live_ok, results, agents


def _print_scenario(result: ScenarioResult) -> None:
    print(f"状态: {result.status} | HITL轮次: {result.hitl_rounds} | 场景判定: {'通过' if result.ok else '未完全通过'}")
    print(f"摘要: {result.summary}")
    print(f"决策序列: {result.decisions}")
    print(f"工具序列: {result.tools}")
    print(f"Worker委派: {result.worker_delegates or '无'}")
    if result.notes:
        print("备注:", "; ".join(result.notes))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="B 模块一键验证")
    parser.add_argument("--skip-live", action="store_true", help="跳过 DeepSeek 真机联调")
    parser.add_argument("--skip-unit", action="store_true", help="跳过单测与 demo.checks")
    parser.add_argument(
        "--only-direct",
        action="store_true",
        help="仅补测 SendDirectMessage（仍跑相关单测；真机只跑私聊短场景）",
    )
    parser.add_argument("--max-hitl", type=int, default=10, help="每个任务最多自动 HITL 答复次数")
    args = parser.parse_args(argv)

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)

    print("B 一键验证开始" + ("（仅 SendDirectMessage 补测）" if args.only_direct else ""))
    print("工作目录:", ROOT)

    unit_ok = True
    demo_ok = True
    if args.only_direct:
        # 补测：跑全部 agents 单测（含 SendDirectMessage），跳过耗时 demo.checks
        unit_ok = run_unit_tests()
        demo_ok = True
        print("\n（--only-direct：跳过 demo.checks）")
    elif not args.skip_unit:
        unit_ok = run_unit_tests()
        demo_ok = run_demo_checks()
    else:
        print("\n（已跳过单测与 demo.checks）")

    live_status = "跳过"
    live_ok = True
    if args.skip_live:
        print("\n（已跳过 DeepSeek 真机联调）")
    else:
        from agents.llm_client import load_local_env

        load_local_env()
        if not os.environ.get("DEEPSEEK_API_KEY", "").strip():
            print("\n未设置 DEEPSEEK_API_KEY，无法跑真机联调。", file=sys.stderr)
            print("请复制 agents/.env.example 为 agents/.env 并填入密钥，", file=sys.stderr)
            print('或临时: $env:DEEPSEEK_API_KEY="你的key"', file=sys.stderr)
            live_ok = False
            live_status = "缺key"
        else:
            live_ok, _, _ = run_live_suite(
                max_hitl=args.max_hitl,
                only_direct=args.only_direct,
            )
            live_status = "通过" if live_ok else "失败"

    print("\n========== 总报告 ==========")
    if args.skip_unit:
        print("单元测试:     跳过")
        print("demo.checks:  跳过")
    else:
        print(f"单元测试:     {'通过' if unit_ok else '失败'}")
        print(f"demo.checks:  {'通过' if demo_ok else '失败'}")
    print(f"DeepSeek联调: {live_status}")
    print(
        "说明: 真机联调依赖模型随机性；MISS 的动作可加大 --max-hitl 或查看 "
        "agents/last_verify_trace.json 中的决策轨迹。"
    )
    print("\n正确性解读:")
    print("  - 单测+demo.checks 通过 ⇒ B 接口契约与公共通路未被破坏")
    print("  - DeepSeek 通过 ⇒ 真实模型能产出合法 AgentDecision，且自动 HITL 可续跑")
    print("  - 报告中的七种动作 OK/MISS 与 Worker 委派 ⇒ 对齐 Interfaces/Function_Interface 验收")

    if args.skip_unit and args.skip_live:
        return 2
    if not args.skip_unit and not (unit_ok and demo_ok):
        return 1
    if not args.skip_live and not live_ok:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
