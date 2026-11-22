"""Task1 成果摘要：供 A 在启动同场景 Task2 时注入 goal / memories。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from contracts import (
    ArtifactRef,
    HumanReply,
    HumanRequest,
    Message,
    Subtask,
    ToolRecord,
)

_PATH_ARG_KEYS = (
    "path",
    "relative_path",
    "file",
    "filename",
    "filepath",
    "target",
    "source",
    "output",
    "dest",
    "destination",
)


def _as_str(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _paths_from_mapping(data: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for key, value in data.items():
        key_l = str(key).lower()
        if key_l in _PATH_ARG_KEYS or key_l.endswith("_path") or key_l.endswith("_file"):
            text = _as_str(value)
            if text is not None:
                found.append(text)
        elif isinstance(value, dict):
            found.extend(_paths_from_mapping(value))
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    found.extend(_paths_from_mapping(item))
                else:
                    text = _as_str(item)
                    if text is not None and ("/" in text or "\\" in text or "." in text):
                        found.append(text)
    return found


def _unique(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _collect_paths(
    artifacts: Sequence[ArtifactRef],
    tool_records: Sequence[ToolRecord],
) -> list[str]:
    paths: list[str] = []
    for item in artifacts:
        if item.name:
            paths.append(item.name)
    for record in tool_records:
        if record.result.status != "succeeded":
            continue
        paths.extend(_paths_from_mapping(dict(record.request.arguments)))
        if isinstance(record.result.data, dict):
            paths.extend(_paths_from_mapping(dict(record.result.data)))
        for item in record.result.artifacts:
            if item.name:
                paths.append(item.name)
    return _unique(paths)


def _human_preferences(
    human_replies: Sequence[tuple[HumanRequest, HumanReply]],
    messages: Sequence[Message],
) -> list[str]:
    prefs: list[str] = []
    for req, reply in human_replies:
        answer = reply.text or reply.kind
        prefs.append(f"问：{req.prompt} → 答：{answer}")
    # 没有结构化答复时，摘几条用户消息作弱提示
    if not prefs:
        for msg in messages:
            if msg.sender_id and "user" in msg.sender_id.lower() and msg.text.strip():
                prefs.append(msg.text.strip())
                if len(prefs) >= 3:
                    break
    return prefs[:8]


def compose_task_outcome_summary(
    *,
    goal: str,
    task_status: str | None = None,
    finish_summary: str | None = None,
    subtasks: Sequence[Subtask] = (),
    artifacts: Sequence[ArtifactRef] = (),
    tool_records: Sequence[ToolRecord] = (),
    messages: Sequence[Message] = (),
    human_replies: Sequence[tuple[HumanRequest, HumanReply]] = (),
) -> str:
    """把上一任务结果压成固定结构的中文摘要，供 Task2 交接。

    A 用法建议：
      summary = agents.compose_task_outcome_summary(...)
      # 写入 MemoryEntry.lesson，或拼到 Task2 start_task(..., goal=summary + \"\\n\\n\" + task2_goal)
    """
    status = task_status or "unknown"
    root_summary = finish_summary or ""
    if not root_summary:
        for step in subtasks:
            if step.parent_subtask_id is None and step.summary:
                root_summary = step.summary
                break
    if not root_summary:
        completed = [s.summary for s in subtasks if s.summary]
        root_summary = "；".join(completed[:3]) if completed else "（无 Finish.summary）"

    artifact_lines = [
        f"- {item.name} (id={item.artifact_id}, type={item.media_type}, owner={item.owner_agent_id})"
        for item in artifacts
    ]
    if not artifact_lines:
        artifact_lines = ["- （无产物引用）"]

    paths = _collect_paths(artifacts, tool_records)
    path_lines = [f"- {p}" for p in paths] or ["- （未从工具记录推断到路径；Task2 请先 list_files）"]

    subtask_lines = [
        f"- [{step.status}] {step.assignee_id}: {step.goal}"
        + (f" | summary={step.summary}" if step.summary else "")
        for step in subtasks
    ]
    if not subtask_lines:
        subtask_lines = ["- （无子任务记录）"]

    prefs = _human_preferences(human_replies, messages)
    pref_lines = [f"- {p}" for p in prefs] or ["- （无明确用户确认）"]

    read_tools = ["list_files", "read_file"]
    available_hint = "、".join(read_tools)

    sections = [
        "【Task1 成果摘要】",
        f"目标: {goal.strip() or '（空）'}",
        f"状态: {status}",
        f"完成说明: {root_summary}",
        "关键决策与用户偏好:",
        *pref_lines,
        "子任务:",
        *subtask_lines,
        "产物清单:",
        *artifact_lines,
        "代码与数据位置提示:",
        *path_lines,
        "Task2 建议先执行:",
        f"- 优先 call_tool 使用 {available_hint} 读取上列路径与产物，再安排扩展/看板/HTML 等工作；禁止冷启动重写。",
    ]
    return "\n".join(sections)
