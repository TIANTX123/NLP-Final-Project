"""角色 prompt 与 AgentContext 序列化。"""

from __future__ import annotations

import json
from typing import Any

from contracts import AgentContext, AgentSpec, ToolSpec

from agents.roles import get_agent


ACTION_SCHEMA_HINT = """
你必须只输出一个 JSON 对象，且只包含一个动作。不要输出解释文字。
可用 action：
- send_message: {action, conversation_id, text}
- send_direct_message: {action, human_id, text}
- delegate: {action, assignee_id, goal, depends_on?, revises_subtask_id?}
- respond_to_delegation: {action, subtask_id, response=accept|decline|request_changes, note?}
- call_tool: {action, name, arguments, approval_prompt?}
- ask_human: {action, conversation_id, recipient_id, question}
- finish: {action, outcome=completed|partial|failed, summary, artifacts?}
artifacts 项形如 {artifact_id, owner_agent_id, name, media_type}，只能引用上下文已有产物，禁止伪造。
""".strip()


COMMON_RULES = """
规则：
1. 普通聊天（task_id、goal、active_subtask 均为 null）只能 send_message 或 send_direct_message。
2. 若 active_subtask.status 为 proposed，本轮必须 respond_to_delegation。
3. 每次只返回一个动作。根据目标、自身能力、协作者能力和已有结果自主判断：自己做、委派、接受、拒绝或 request_changes。
4. 非协调者也可以在需要时 delegate 给其他 Agent。
5. 调用工具前确认 name 在可用工具列表中，arguments 满足 schema。
6. 只有在看到对应工具成功记录或已有可信产物时，才能声称“已创建文件/已运行代码/已提交或推送 Git”。纯文字知识答复可以直接 finish(completed)。
7. 文档产物只用 .md / .txt。参考近期 tool_records 与子任务，避免无进展的重复动作。
8. 歧义时 ask_human；关键工具可带 approval_prompt。
9. 需要与用户私下确认范围、敏感细节或不希望群聊刷屏时，优先 send_direct_message(human_id=任务用户, text=...)；确认后再在群聊 send_message 简短同步。ask_human 用于需要正式挂起等待答复的澄清。
""".strip()


ROLE_HINTS = {
    "coordinator": "你是协调者：拆解目标、协商角色、委派与汇总；可依据子任务结果 finish。",
    "researcher": (
        "你是检索者：搜索、下载、澄清范围、资料交接；需要写作或脚本时可委派 writer。"
        "范围不清时可用 send_direct_message 私聊用户确认。"
    ),
    "writer": "你是写作者/分析者：写 md/txt、脚本测试运行；缺资料时可委派 researcher。",
}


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
    return {
        "task_id": context.task_id,
        "goal": context.goal,
        "agent_id": context.agent_id,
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
            for msg in context.visible_messages[-20:]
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
            for item in context.memories
        ],
    }


def build_system_prompt(agent_id: str, spec: AgentSpec | None = None) -> str:
    role_spec = spec or get_agent(agent_id)
    role_line = ROLE_HINTS.get(agent_id, "你是多智能体系统中的一名协作 Agent。")
    if role_spec is not None:
        caps = ", ".join(role_spec.capabilities) or "未声明"
        role_line += f" 角色={role_spec.role}；能力=[{caps}]。"
    return "\n\n".join([role_line, COMMON_RULES, ACTION_SCHEMA_HINT])


def build_messages(context: AgentContext) -> list[dict[str, str]]:
    payload = serialize_context(context)
    user_content = (
        "根据以下 AgentContext 选择下一步唯一动作，输出 JSON。\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )
    return [
        {"role": "system", "content": build_system_prompt(context.agent_id)},
        {"role": "user", "content": user_content},
    ]
