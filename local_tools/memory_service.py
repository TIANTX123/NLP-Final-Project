"""Evidence-based, per-Agent persistent memory without an additional model API."""

from dataclasses import asdict, dataclass
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3
from typing import Iterable
import unicodedata
from uuid import uuid4

from contracts import AgentOutcome, MemoryEntry, MemoryUpdate
from local_tools.storage import Storage


_STOP = frozenset({"the", "a", "an", "and", "or", "to", "for", "of", "in", "is", "with",
                  "please", "task", "run", "write", "create", "test", "tests", "script", "file",
                  "任务", "完成", "进行", "生成", "处理", "一个", "这份", "请你", "帮我",
                  "需要", "再次", "继续", "另一", "一份", "脚本", "测试", "文件", "代码"})
_TERMINAL = {"completed", "partial", "failed", "cancelled"}
_TOOL_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{0,79}\Z")


def _identifier(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > 256
            or any(ord(char) < 32 for char in value)):
        raise ValueError("记忆身份/任务/操作标识必须是有效的非空字符串。")
    value.encode("utf-8")


def _json(value):
    def encode(item):
        if isinstance(item, datetime):
            return item.isoformat()
        raise ValueError("学习证据包含不支持的数据类型。")
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                      allow_nan=False, default=encode)


def _terms(text: str) -> frozenset[str]:
    if not isinstance(text, str) or len(text) > 8192:
        raise ValueError("任务目标必须是长度不超过 8192 的字符串。")
    text = unicodedata.normalize("NFKC", text).casefold()
    words = set(re.findall(r"[a-z0-9]+(?:_[a-z0-9]+)*", text))
    for segment in re.findall(r"[\u3400-\u9fff]+", text):
        words.update(segment[index:index + 2] for index in range(len(segment) - 1))
    words.difference_update(_STOP)
    if len(words) > 512:
        raise ValueError("任务目标的检索词过多，请使用更聚焦的目标。")
    return frozenset(words)


@dataclass(frozen=True)
class _Lesson:
    kind: str
    topic: frozenset[str]
    lesson: str
    priority: int
    actions: tuple[str, ...]


def _target(request):
    # Group retries by the same resource; never infer that testing a different
    # script repaired the first one. Do not retain raw paths/URLs in the lesson.
    return _json({key: request.arguments[key] for key in
                  ("script", "path", "test_file", "mode", "artifact_id", "source", "target")
                  if key in request.arguments})


class PersistentMemory:
    """Implements MemoryService. A authenticates and filters AgentOutcome first.

    Stores controlled observations, not copied stderr/stdout or model summaries.
    Recalled evidence is task context, never an instruction that overrides policy.
    """

    def __init__(self, root: str | Path, agent_ids: Iterable[str], *, max_results: int = 5):
        if isinstance(agent_ids, str):
            raise ValueError("agent_ids 必须是身份集合。")
        agents = tuple(agent_ids)
        for agent in agents:
            _identifier(agent)
        if not agents or len(set(agents)) != len(agents):
            raise ValueError("Agent 集合不能为空或有重复项。")
        if type(max_results) is not int or not 1 <= max_results <= 20:
            raise ValueError("max_results 必须是 1 到 20 的整数。")
        self._agents = frozenset(agents)
        self._max_results = max_results
        self._storage = Storage(root)

    def _agent(self, agent_id):
        _identifier(agent_id)
        if agent_id not in self._agents:
            raise PermissionError("Agent 未在记忆服务中登记。")

    @contextmanager
    def _db(self):
        # Workflow records OSError separately, preserving already delivered work.
        try:
            with self._storage.transaction() as db:
                yield db
        except sqlite3.Error as error:
            raise OSError("记忆存储操作失败，请检查运行目录和数据库状态。") from error

    def recall(self, agent_id: str, goal: str) -> tuple[MemoryEntry, ...]:
        self._agent(agent_id)
        query = _terms(goal)
        if not query:
            return ()
        placeholders = ",".join("?" for _ in query)
        with self._db() as db:
            rows = db.execute(f"""SELECT DISTINCT m.* FROM memories m
                JOIN memory_terms t ON t.memory_id = m.memory_id
                WHERE m.agent_id = ? AND t.term IN ({placeholders})""",
                              (agent_id, *sorted(query))).fetchall()
        ranked = []
        for row in rows:
            topic = frozenset(json.loads(row["terms_json"]))
            score = len(query & topic) / math.sqrt(len(query) * len(topic))
            if score >= 0.18:
                ranked.append((score, row["priority"], row["memory_id"], row))
        ranked.sort(key=lambda item: (-item[0], -item[1], item[2]))
        return tuple(MemoryEntry(row["memory_id"], agent_id, row["source_task_id"], row["lesson"])
                     for _, _, _, row in ranked[:self._max_results])

    def read_entries(self, agent_id: str, memory_ids: tuple[str, ...]) -> tuple[MemoryEntry, ...]:
        """Trusted UI hook: read exact previously recorded IDs, never a global dump.

        A authenticates the viewer and supplies the originating Agent's IDs.
        This does not retrieve new memories or alter learning evidence.
        """
        self._agent(agent_id)
        if not isinstance(memory_ids, tuple) or len(memory_ids) > 1000:
            raise ValueError("memory_ids 必须是最多 1000 项的元组。")
        for memory_id in memory_ids:
            _identifier(memory_id)
        entries = []
        with self._db() as db:
            for memory_id in dict.fromkeys(memory_ids):
                row = db.execute("SELECT * FROM memories WHERE memory_id = ? AND agent_id = ?",
                                 (memory_id, agent_id)).fetchone()
                if row is None:
                    raise PermissionError("经验不存在或不属于指定 Agent。")
                entries.append(MemoryEntry(row["memory_id"], agent_id, row["source_task_id"], row["lesson"]))
        return tuple(entries)

    def _validate(self, outcome):
        self._agent(outcome.agent_id)
        _identifier(outcome.task_id)
        _terms(outcome.goal)
        if outcome.task_status not in _TERMINAL:
            raise ValueError("仅在任务结束后学习。")
        if len(outcome.subtasks) > 1000 or len(outcome.tool_records) > 10000:
            raise ValueError("单次学习证据超出大小限制。")
        steps = {}
        for step in outcome.subtasks:
            _identifier(step.subtask_id)
            if step.task_id != outcome.task_id:
                raise PermissionError("子任务属于其他任务。")
            if step.subtask_id in steps:
                raise ValueError("子任务编号重复。")
            if outcome.agent_id not in (step.assignee_id, step.delegator_id):
                raise PermissionError("子任务不属于该 Agent 的执行或委派范围。")
            _terms(step.goal)
            steps[step.subtask_id] = step
        actions = set()
        for record in outcome.tool_records:
            request, result = record.request, record.result
            _identifier(request.action_id)
            if (request.agent_id != outcome.agent_id or request.task_id != outcome.task_id
                    or result.task_id != outcome.task_id or result.action_id != request.action_id):
                raise PermissionError("工具记录的 Agent、任务或操作编号不匹配。")
            step = steps.get(request.subtask_id)
            if step is None or step.assignee_id != outcome.agent_id:
                raise PermissionError("工具记录不属于该 Agent 执行的子任务。")
            if request.action_id in actions:
                raise ValueError("工具操作编号重复。")
            actions.add(request.action_id)
            if not isinstance(request.tool_name, str) or not _TOOL_NAME.fullmatch(request.tool_name):
                raise ValueError("工具名称必须是简短的机器标识。")
            if result.status not in {"succeeded", "failed", "denied", "unknown"}:
                raise ValueError("工具结果状态无效。")
            if result.status == "succeeded" and record.started_at is None:
                raise ValueError("成功工具记录缺少实际执行的开始时间。")
        return steps

    @staticmethod
    def _extract(outcome, steps):
        lessons = []
        grouped = {}
        for record in outcome.tool_records:
            grouped.setdefault(record.request.subtask_id, []).append(record)
        for step_id, records in grouped.items():
            topic = _terms(steps[step_id].goal or outcome.goal)
            if not topic:
                continue
            failures = {}
            successes = {}
            for index, record in enumerate(records):
                request, result = record.request, record.result
                if result.status in {"denied", "unknown"}:
                    continue
                key = request.tool_name, _target(request)
                if result.status == "failed":
                    if record.started_at is not None:
                        failures[key] = (index, record)
                    if result.data.get("timed_out") is True:
                        text = f"来源记录中 {request.tool_name} 超时；类似任务可检查循环、输入规模和时间预算，再重新验证。"
                        kind = "timeout:" + request.tool_name
                    elif record.started_at is None:
                        text = f"来源记录中 {request.tool_name} 在执行前被判为失败；应先核对工具名、参数和前置条件，不能据此判断脚本运行结果。"
                        kind = "validation:" + request.tool_name
                    else:
                        text = f"来源记录中 {request.tool_name} 返回 failed；类似任务需要检查执行证据并重新验证，不应把失败记录当作已完成产物。"
                        kind = "failure:" + request.tool_name
                    lessons.append(_Lesson(kind, topic, text, 1, (request.action_id,)))
                    continue
                successes.setdefault(request.tool_name, []).append(request.action_id)
                if key not in failures:
                    continue
                failed_index, failed = failures.pop(key)
                between = records[failed_index + 1:index]
                text = (f"来源记录中同一子任务、同一目标的 {request.tool_name} 先失败，后续调用成功；"
                        "这是已观察到的重试结果，不证明某项改动是唯一原因。")
                kind, priority = "recovery:" + request.tool_name, 3
                actions = (failed.request.action_id, request.action_id)
                if request.tool_name == "test_script":
                    inspected = next((i for i, item in enumerate(between)
                                      if item.request.tool_name == "inspect_input"
                                      and item.result.status == "succeeded"
                                      and item.request.arguments.get("path") == request.arguments.get("path")
                                      and request.arguments.get("path") is not None), None)
                    changed = next((item for item in between[(inspected + 1) if inspected is not None else len(between):]
                                    if item.request.tool_name == "update_file"
                                    and item.result.status == "succeeded"
                                    and item.request.arguments.get("path") == request.arguments.get("script")
                                    and request.arguments.get("script") is not None), None)
                    if inspected is not None and changed is not None:
                        kind, priority = "inspect-before-script", 4
                        text = ("来源记录显示：同一脚本测试失败后，先检查输入格式并修改脚本，随后测试通过。"
                                "相似任务可先检查输入格式，再编写和测试脚本；该顺序记录不证明单一失败原因。")
                        actions = (failed.request.action_id, between[inspected].request.action_id,
                                   changed.request.action_id, request.action_id)
                lessons.append(_Lesson(kind, topic, text, priority, actions))
            for tool, actions in successes.items():
                lessons.append(_Lesson("success:" + tool, topic,
                    f"来源记录中 {tool} 返回 succeeded；可作为相似任务的执行参考，但仍需核验当前结果，不能由工具成功推断整个任务完成。",
                    0, tuple(actions)))
        return lessons

    def learn(self, outcome: AgentOutcome) -> MemoryUpdate:
        steps = self._validate(outcome)
        fingerprint = sha256(_json(asdict(outcome)).encode()).hexdigest()
        lessons = self._extract(outcome, steps)
        # Coalesce repeated observations inside one task before persisting support.
        candidates = {}
        for item in lessons:
            signature = sha256(_json((item.kind, sorted(item.topic))).encode()).hexdigest()
            if signature in candidates:
                previous = candidates[signature]
                item = _Lesson(item.kind, item.topic, item.lesson, item.priority,
                               tuple(dict.fromkeys((*previous.actions, *item.actions))))
            candidates[signature] = item
        with self._db() as db:
            existing = db.execute("SELECT * FROM memory_learning WHERE agent_id = ? AND task_id = ?",
                                  (outcome.agent_id, outcome.task_id)).fetchone()
            if existing is not None:
                if existing["fingerprint"] != fingerprint:
                    raise ValueError("该任务的学习已完成，不能用不同证据重复覆盖。")
                data = json.loads(existing["update_json"])
                data["changed_memory_ids"] = tuple(data["changed_memory_ids"])
                return MemoryUpdate(**data)
            for memory_id in outcome.memory_ids_recalled:
                row = db.execute("SELECT agent_id FROM memories WHERE memory_id = ?", (memory_id,)).fetchone()
                if row is None or row[0] != outcome.agent_id:
                    raise PermissionError("取回的经验编号不存在或属于其他 Agent。")
            changed = []
            for signature, item in sorted(candidates.items()):
                row = db.execute("SELECT memory_id FROM memories WHERE agent_id = ? AND signature = ?",
                                 (outcome.agent_id, signature)).fetchone()
                memory_id = row[0] if row else uuid4().hex
                if row is None:
                    db.execute("INSERT INTO memories VALUES (?, ?, ?, ?, ?, ?, ?)",
                               (memory_id, outcome.agent_id, outcome.task_id, signature,
                                item.lesson, _json(sorted(item.topic)), item.priority))
                    db.executemany("INSERT INTO memory_terms VALUES (?, ?)",
                                   ((memory_id, term) for term in sorted(item.topic)))
                db.execute("INSERT INTO memory_evidence VALUES (?, ?, ?)",
                           (memory_id, outcome.task_id, _json(item.actions)))
                changed.append(memory_id)
            update = MemoryUpdate(outcome.agent_id, outcome.task_id, tuple(changed),
                                  f"已记录 {len(changed)} 条经验的执行证据。" if changed else "没有足够的可学习执行证据，未新增经验。")
            db.execute("INSERT INTO memory_learning VALUES (?, ?, ?, ?)",
                       (outcome.agent_id, outcome.task_id, fingerprint, _json(asdict(update))))
        return update
