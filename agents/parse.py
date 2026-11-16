"""将模型 JSON 输出解析为 contracts 中的 AgentDecision。"""

from __future__ import annotations

import json
import re
from typing import Any

from contracts import (
    AgentDecision,
    ArtifactRef,
    AskHuman,
    CallTool,
    Delegate,
    Finish,
    RespondToDelegation,
    SendDirectMessage,
    SendMessage,
)


class ParseError(ValueError):
    """模型输出无法解析为合法 AgentDecision。"""


_ACTION_ALIASES = {
    "send_message": "send_message",
    "sendmessage": "send_message",
    "send_direct_message": "send_direct_message",
    "senddirectmessage": "send_direct_message",
    "delegate": "delegate",
    "respond_to_delegation": "respond_to_delegation",
    "respondtodelegation": "respond_to_delegation",
    "call_tool": "call_tool",
    "calltool": "call_tool",
    "ask_human": "ask_human",
    "askhuman": "ask_human",
    "finish": "finish",
}


def _require_str(data: dict[str, Any], key: str) -> str:
    if key not in data:
        raise ParseError(f"缺少字段: {key}")
    value = data[key]
    if not isinstance(value, str):
        raise ParseError(f"字段 {key} 必须是字符串")
    return value


def _optional_str(data: dict[str, Any], key: str, default: str | None = None) -> str | None:
    if key not in data or data[key] is None:
        return default
    value = data[key]
    if not isinstance(value, str):
        raise ParseError(f"字段 {key} 必须是字符串")
    return value


def _extract_json_object(text: str) -> dict[str, Any]:
    raw = text.strip()
    if not raw:
        raise ParseError("模型输出为空")

    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        raw = fence.group(1)
    else:
        start = raw.find("{")
        end = raw.rfind("}")
        if start < 0 or end <= start:
            raise ParseError("模型输出中未找到 JSON 对象")
        raw = raw[start : end + 1]

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ParseError(f"JSON 解析失败: {exc}") from exc
    if not isinstance(payload, dict):
        raise ParseError("顶层 JSON 必须是对象")
    return payload


def _parse_artifacts(items: Any) -> tuple[ArtifactRef, ...]:
    if items is None:
        return ()
    if not isinstance(items, list):
        raise ParseError("artifacts 必须是数组")
    artifacts: list[ArtifactRef] = []
    for item in items:
        if not isinstance(item, dict):
            raise ParseError("artifact 必须是对象")
        artifacts.append(
            ArtifactRef(
                artifact_id=_require_str(item, "artifact_id"),
                owner_agent_id=_require_str(item, "owner_agent_id"),
                name=_require_str(item, "name"),
                media_type=_require_str(item, "media_type"),
            )
        )
    return tuple(artifacts)


def _coerce_tool_named_as_action(data: dict[str, Any], action_raw: str) -> CallTool | None:
    """模型常把工具名误写成 action（如 share_artifact）；尽量纠成 call_tool。"""
    name = action_raw.strip()
    if not name or name.lower() in _ACTION_ALIASES:
        return None
    if "arguments" in data and data["arguments"] is not None:
        arguments = data["arguments"]
        if not isinstance(arguments, dict):
            raise ParseError("arguments 必须是对象")
        return CallTool(
            name=name,
            arguments=arguments,
            approval_prompt=_optional_str(data, "approval_prompt"),
        )
    # {"action":"share_artifact","artifact_id":"...","receiver":"..."}
    reserved = {"action", "approval_prompt"}
    extras = {key: value for key, value in data.items() if key not in reserved}
    if extras and all(isinstance(value, str) for value in extras.values()):
        return CallTool(
            name=name,
            arguments=extras,
            approval_prompt=_optional_str(data, "approval_prompt"),
        )
    return None


def parse_decision(text: str) -> AgentDecision:
    """把模型文本解析为一个 AgentDecision；失败抛出 ParseError。"""
    data = _extract_json_object(text)
    action_raw = data.get("action")
    if not isinstance(action_raw, str):
        raise ParseError("缺少 action 字符串字段")
    action = _ACTION_ALIASES.get(action_raw.strip().lower())
    if action is None:
        coerced = _coerce_tool_named_as_action(data, action_raw)
        if coerced is not None:
            return coerced
        raise ParseError(f"未知 action: {action_raw}")

    if action == "send_message":
        return SendMessage(
            conversation_id=_require_str(data, "conversation_id"),
            text=_require_str(data, "text"),
        )
    if action == "send_direct_message":
        return SendDirectMessage(
            human_id=_require_str(data, "human_id"),
            text=_require_str(data, "text"),
        )
    if action == "delegate":
        depends = data.get("depends_on", ())
        if depends is None:
            depends = ()
        if not isinstance(depends, (list, tuple)):
            raise ParseError("depends_on 必须是数组")
        if not all(isinstance(item, str) for item in depends):
            raise ParseError("depends_on 元素必须是字符串")
        return Delegate(
            assignee_id=_require_str(data, "assignee_id"),
            goal=_require_str(data, "goal"),
            depends_on=tuple(depends),
            revises_subtask_id=_optional_str(data, "revises_subtask_id"),
        )
    if action == "respond_to_delegation":
        response = _require_str(data, "response")
        if response not in {"accept", "decline", "request_changes"}:
            raise ParseError("response 必须是 accept / decline / request_changes")
        note = _optional_str(data, "note", "") or ""
        return RespondToDelegation(
            subtask_id=_require_str(data, "subtask_id"),
            response=response,  # type: ignore[arg-type]
            note=note,
        )
    if action == "call_tool":
        arguments = data.get("arguments", {})
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise ParseError("arguments 必须是对象")
        return CallTool(
            name=_require_str(data, "name"),
            arguments=arguments,
            approval_prompt=_optional_str(data, "approval_prompt"),
        )
    if action == "ask_human":
        return AskHuman(
            conversation_id=_require_str(data, "conversation_id"),
            recipient_id=_require_str(data, "recipient_id"),
            question=_require_str(data, "question"),
        )
    if action == "finish":
        outcome = _require_str(data, "outcome")
        if outcome not in {"completed", "partial", "failed"}:
            raise ParseError("outcome 必须是 completed / partial / failed")
        return Finish(
            outcome=outcome,  # type: ignore[arg-type]
            summary=_require_str(data, "summary"),
            artifacts=_parse_artifacts(data.get("artifacts")),
        )
    raise ParseError(f"未处理的 action: {action}")
