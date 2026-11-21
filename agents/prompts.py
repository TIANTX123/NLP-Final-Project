"""角色 prompt 与 AgentContext 序列化。"""

from __future__ import annotations

import json
from typing import Any

from contracts import AgentContext, ToolSpec

from agents.roles import DEFAULT_PACK, ScenarioPack


ACTION_SCHEMA_HINT = """
你必须只输出一个 JSON 对象，且只包含一个动作。不要输出解释文字。
可用 action（只能是下列七种之一；工具名本身不是 action）：
- send_message: {action, conversation_id, text}
- send_direct_message: {action, human_id, text}
- delegate: {action, assignee_id, goal, depends_on?, revises_subtask_id?}
- respond_to_delegation: {action, subtask_id, response=accept|decline|request_changes, note?}
- call_tool: {action, name, arguments, approval_prompt?}  ← 调工具必须用这个，例如 name=share_artifact
- ask_human: {action, conversation_id, recipient_id, question}
- finish: {action, outcome=completed|partial|failed, summary, artifacts?}
artifacts 项形如 {artifact_id, owner_agent_id, name, media_type}，只能引用上下文已有产物，禁止伪造。
禁止把 share_artifact / read_file / search 等工具名直接写成 action 字段。
""".strip()


COMMON_RULES = """
规则：
1. 普通聊天（task_id、goal、active_subtask 均为 null）只能 send_message 或 send_direct_message。
2. 若 active_subtask.status 为 proposed，本轮必须 respond_to_delegation。
3. 每次只返回一个动作。根据目标、自身能力、协作者能力和已有结果自主判断：自己做、委派、接受、拒绝或 request_changes。
4. 非协调者也可以在需要时 delegate 给其他 Agent。
5. 调用工具必须 action=call_tool，且 name 在可用工具列表中，arguments 满足 schema；不要把工具名当作 action。
6. 只有在看到对应工具成功记录或已有可信产物时，才能声称“已创建文件/已运行代码/已提交或推送 Git/已写出 HTML”。纯文字知识答复可以直接 finish(completed)。
7. 普通文档产物优先用 .md / .txt；幻灯片、演示或明确要求浏览器翻页展示时，允许 .html（media_type=text/html）。参考近期 tool_records 与子任务，避免无进展的重复动作。
8. 若 goal、memories 或 continuity_hints 表明这是同一场景续作（扩展既有系统、看板、沿用预约/取消记录、沿用客户画像或 Task1 成果摘要等）：优先 call_tool 读取摘要中列出的代码、数据与产物路径，禁止无视已有实现冷启动重写；协调者委派时须在子任务 goal 中点名要复用的文件或数据。
9. 根任务或可交接子任务的 Finish.summary 须写清关键决策、产物名称与可复用路径，便于后续 Task2 摘要与读取。
10. 歧义时 ask_human；关键工具可带 approval_prompt。
11. 需要与用户私下确认范围、敏感细节或不希望群聊刷屏时，优先 send_direct_message(human_id=任务用户, text=...)；确认后再在群聊 send_message 简短同步。ask_human 用于需要正式挂起等待答复的澄清。
12. revises_subtask_id 仅当该 id 是当前 active_subtask 的直接子任务、status 为 changes_requested、且 depends_on 与该子任务原 depends_on 完全一致时才能填写；否则新建委派，不要带 revises_subtask_id。
""".strip()

# 续作场景关键词：扩大消息窗口并提炼 continuity_hints。
_CONTINUATION_MARKERS = (
    "task1",
    "task 1",
    "task2",
    "task 2",
    "续作",
    "延续",
    "扩展",
    "extend",
    "dashboard",
    "看板",
    "booking record",
    "预约记录",
    "取消记录",
    "成果摘要",
    "prior task",
    "previous task",
    "同一场景",
    "客户画像",
    "html",
    "幻灯片",
)

_PATHISH_MARKERS = (
    ".py",
    ".js",
    ".ts",
    ".html",
    ".md",
    ".txt",
    ".json",
    ".csv",
    "/",
    "\\",
    "path",
    "artifact",
    "产物",
    "workspace",
    "booking",
    "data",
)


def looks_like_continuation(*texts: str | None) -> bool:
    """goal / memories 等文本是否像同一场景续作。"""
    blob = " ".join(t for t in texts if t).lower()
    return any(marker in blob for marker in _CONTINUATION_MARKERS)


def _memory_is_pathish(lesson: str) -> bool:
    lowered = lesson.lower()
    return any(marker in lowered for marker in _PATHISH_MARKERS)


def _continuity_hints(context: AgentContext) -> list[dict[str, Any]]:
    """把含路径/产物线索的 memories 与产物名提到前面，供模型优先关注。"""
    hints: list[dict[str, Any]] = []
    for item in context.memories:
        if _memory_is_pathish(item.lesson) or looks_like_continuation(item.lesson):
            hints.append(
                {
                    "kind": "memory",
                    "memory_id": item.memory_id,
                    "source_task_id": item.source_task_id,
                    "lesson": item.lesson,
                }
            )
    for item in context.artifacts:
        hints.append(
            {
                "kind": "artifact",
                "artifact_id": item.artifact_id,
                "name": item.name,
                "media_type": item.media_type,
                "owner_agent_id": item.owner_agent_id,
            }
        )
    return hints


def _tool_brief(spec: ToolSpec) -> dict[str, Any]:
    return {
        "name": spec.name,
        "description": spec.description,
        "input_schema": spec.input_schema,
        "requires_approval": spec.requires_approval,
    }


def serialize_context(context: AgentContext) -> dict[str, Any]:
    """把 AgentContext 压成可放入 prompt 的紧凑 JSON 结构。"""
    step = context.active_subtask
    memory_lessons = tuple(item.lesson for item in context.memories)
    continuation = looks_like_continuation(
        context.goal,
        None if step is None else step.goal,
        *memory_lessons,
    )
    message_window = 40 if continuation else 20
    # 含路径/产物线索的 memories 排到前面，其余保持相对顺序。
    ordered_memories = sorted(
        context.memories,
        key=lambda item: (
            0
            if (_memory_is_pathish(item.lesson) or looks_like_continuation(item.lesson))
            else 1
        ),
    )
    hints = _continuity_hints(context)
    return {
        "task_id": context.task_id,
        "goal": context.goal,
        "agent_id": context.agent_id,
        "continuation": continuation,
        "continuity_hints": hints,
        "active_subtask": None
        if step is None
        else {
            "subtask_id": step.subtask_id,
            "parent_subtask_id": step.parent_subtask_id,
            "delegator_id": step.delegator_id,
            "assignee_id": step.assignee_id,
            "goal": step.goal,
            "depends_on": list(step.depends_on),
            "status": step.status,
            "negotiation_note": step.negotiation_note,
            "summary": step.summary,
            "artifacts": [
                {
                    "artifact_id": item.artifact_id,
                    "owner_agent_id": item.owner_agent_id,
                    "name": item.name,
                    "media_type": item.media_type,
                }
                for item in step.artifacts
            ],
        },
        "artifacts": [
            {
                "artifact_id": item.artifact_id,
                "owner_agent_id": item.owner_agent_id,
                "name": item.name,
                "media_type": item.media_type,
            }
            for item in context.artifacts
        ],
        "conversations": [
            {
                "conversation_id": chat.conversation_id,
                "kind": chat.kind,
                "participants": [
                    {"participant_id": p.participant_id, "kind": p.kind}
                    for p in chat.participants
                ],
            }
            for chat in context.conversations
        ],
        "visible_messages": [
            {
                "message_id": msg.message_id,
                "conversation_id": msg.conversation_id,
                "sender_id": msg.sender_id,
                "text": msg.text,
                "task_id": msg.task_id,
            }
            for msg in context.visible_messages[-message_window:]
        ],
        "collaborators": [
            {
                "agent_id": agent.agent_id,
                "role": agent.role,
                "capabilities": list(agent.capabilities),
            }
            for agent in context.collaborators
        ],
        "tools": [_tool_brief(spec) for spec in context.tools],
        "subtasks": [
            {
                "subtask_id": item.subtask_id,
                "parent_subtask_id": item.parent_subtask_id,
                "delegator_id": item.delegator_id,
                "assignee_id": item.assignee_id,
                "goal": item.goal,
                "status": item.status,
                "negotiation_note": item.negotiation_note,
                "summary": item.summary,
            }
            for item in context.subtasks
        ],
        "tool_records": [
            {
                "tool_name": record.request.tool_name,
                "arguments": record.request.arguments,
                "subtask_id": record.request.subtask_id,
                "status": record.result.status,
                "data": record.result.data,
                "error": record.result.error,
                "artifacts": [
                    {
                        "artifact_id": item.artifact_id,
                        "owner_agent_id": item.owner_agent_id,
                        "name": item.name,
                        "media_type": item.media_type,
                    }
                    for item in record.result.artifacts
                ],
            }
            for record in context.tool_records[-30:]
        ],
        "human_replies": [
            {
                "request": {
                    "request_id": req.request_id,
                    "kind": req.kind,
                    "prompt": req.prompt,
                    "subtask_id": req.subtask_id,
                    "conversation_id": req.conversation_id,
                    "recipient_id": req.recipient_id,
                },
                "reply": {
                    "kind": reply.kind,
                    "text": reply.text,
                    "sender_id": reply.sender_id,
                },
            }
            for req, reply in context.human_replies
        ],
        "memories": [
            {
                "memory_id": item.memory_id,
                "source_task_id": item.source_task_id,
                "lesson": item.lesson,
            }
            for item in ordered_memories
        ],
    }


def build_system_prompt(agent_id: str, pack: ScenarioPack | None = None) -> str:
    """用当前角色包中的全文 prompt + 通用动作规则。"""
    active = pack or DEFAULT_PACK
    role = active.get(agent_id)
    role_text = active.prompt_for(agent_id)
    if role is not None:
        caps = ", ".join(role.capabilities) or "未声明"
        role_text = f"{role_text}\n角色={role.role}；能力=[{caps}]。"
    return "\n\n".join([role_text, COMMON_RULES, ACTION_SCHEMA_HINT])


def build_messages(context: AgentContext, pack: ScenarioPack | None = None) -> list[dict[str, str]]:
    active = pack or DEFAULT_PACK
    payload = serialize_context(context)
    user_content = (
        "根据以下 AgentContext 选择下一步唯一动作，输出 JSON。\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )
    return [
        {"role": "system", "content": build_system_prompt(context.agent_id, active)},
        {"role": "user", "content": user_content},
    ]
