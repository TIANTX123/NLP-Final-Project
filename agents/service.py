"""DeepSeekAgentService：实现 AgentService，含校验、有限重试与安全回退。

配置口（写入角色，供组装层调用，不在 Interfaces Protocol 内）：
  DeepSeekAgentService(pack=...) / configure_agents(...) / load_pack(...)
运行口（Interfaces 约定）：
  list_agents() / decide(context)
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from contracts import (
    AgentContext,
    AgentDecision,
    AgentSpec,
    ArtifactRef,
    AskHuman,
    CallTool,
    Delegate,
    Finish,
    HumanReply,
    HumanRequest,
    Message,
    RespondToDelegation,
    SendDirectMessage,
    SendMessage,
    Subtask,
    ToolRecord,
    ToolSpec,
)

from agents.llm_client import DeepSeekClient, FakeLLM, LLMClient, LLMError
from agents.outcome_summary import compose_task_outcome_summary
from agents.parse import ParseError, parse_decision
from agents.prompts import build_messages
from agents.roles import DEFAULT_PACK, RoleConfig, ScenarioPack


class DecisionValidationError(ValueError):
    """决策未通过本地硬约束。"""


SIDE_EFFECT_TOOLS = frozenset(
    {
        "create_file",
        "update_file",
        "delete_file",
        "run_script",
        "test_script",
        "download",
        "git_commit",
        "git_push",
        "share_artifact",
    }
)

SIDE_EFFECT_CLAIM_MARKERS = (
    "已创建",
    "已生成",
    "已写入",
    "已删除",
    "已运行",
    "已测试",
    "已提交",
    "已推送",
    "已写出 html",
    "已写出html",
    "created file",
    "wrote file",
    "wrote html",
    "ran script",
    "git push",
    "git commit",
    "pushed",
)


def is_chat_context(context: AgentContext) -> bool:
    """完整聊天判定：task_id、goal、active_subtask 三者皆为空。"""
    return context.task_id is None and context.goal is None and context.active_subtask is None


def _json_type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int) and not isinstance(value, bool):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _type_matches(expected: str, value: Any) -> bool:
    actual = _json_type_name(value)
    if expected == "number":
        return actual in {"integer", "number"}
    if expected == "integer":
        return actual == "integer"
    return actual == expected


def validate_arguments_against_schema(arguments: dict[str, Any], schema: dict[str, Any]) -> None:
    """按 ToolSpec.input_schema 做基础必填与类型检查。"""
    properties = schema.get("properties") or {}
    if not isinstance(properties, dict):
        raise DecisionValidationError("工具 input_schema.properties 非法")
    required = schema.get("required") or []
    if not isinstance(required, list):
        raise DecisionValidationError("工具 input_schema.required 非法")

    for key in required:
        if key not in arguments:
            raise DecisionValidationError(f"缺少必填参数: {key}")

    for key, value in arguments.items():
        if key not in properties:
            raise DecisionValidationError(f"未知参数: {key}")
        prop = properties[key]
        if not isinstance(prop, dict):
            continue
        expected = prop.get("type")
        allowed_types = [expected] if isinstance(expected, str) else expected if isinstance(expected, list) else []
        if allowed_types and not any(isinstance(kind,str) and _type_matches(kind,value) for kind in allowed_types):
            raise DecisionValidationError(
                f"参数 {key} 类型应为 {expected}，实际为 {_json_type_name(value)}"
            )


def _tool_map(context: AgentContext) -> dict[str, ToolSpec]:
    return {spec.name: spec for spec in context.tools}


def _collaborator_ids(context: AgentContext) -> set[str]:
    return {agent.agent_id for agent in context.collaborators}


def _known_artifacts(context: AgentContext) -> dict[str, tuple[str, str, str]]:
    """artifact_id -> (owner, name, media_type)。"""
    known: dict[str, tuple[str, str, str]] = {}
    for item in context.artifacts:
        known[item.artifact_id] = (item.owner_agent_id, item.name, item.media_type)
    if context.active_subtask is not None:
        for item in context.active_subtask.artifacts:
            known[item.artifact_id] = (item.owner_agent_id, item.name, item.media_type)
    for record in context.tool_records:
        for item in record.result.artifacts:
            known[item.artifact_id] = (item.owner_agent_id, item.name, item.media_type)
    for step in context.subtasks:
        for item in step.artifacts:
            known[item.artifact_id] = (item.owner_agent_id, item.name, item.media_type)
    return known


def _claims_side_effect(summary: str) -> bool:
    lowered = summary.lower()
    return any(marker.lower() in lowered for marker in SIDE_EFFECT_CLAIM_MARKERS)


def _has_side_effect_evidence(context: AgentContext) -> bool:
    for record in context.tool_records:
        if record.request.tool_name in SIDE_EFFECT_TOOLS and record.result.status == "succeeded":
            return True
    if context.artifacts:
        return True
    if context.active_subtask and context.active_subtask.artifacts:
        return True
    return False


def validate_decision(context: AgentContext, decision: AgentDecision) -> None:
    """第一层决策校验；失败抛 DecisionValidationError。"""
    chat = is_chat_context(context)
    step = context.active_subtask

    if chat:
        if not isinstance(decision, (SendMessage, SendDirectMessage)):
            raise DecisionValidationError("普通聊天只能返回发消息动作")
        if isinstance(decision, SendMessage):
            allowed = {c.conversation_id for c in context.conversations}
            if decision.conversation_id not in allowed:
                raise DecisionValidationError("conversation_id 不在可见会话中")
        return

    # 非完整聊天：若仍无 active_subtask，但 task 字段存在，不按聊天处理
    if step is None:
        if isinstance(decision, (SendMessage, SendDirectMessage, AskHuman)):
            return
        raise DecisionValidationError(
            "任务上下文缺少 active_subtask，禁止委派/工具/Finish；请澄清或等待调度"
        )

    if step.status == "proposed":
        if not isinstance(decision, RespondToDelegation):
            raise DecisionValidationError("proposed 子任务必须先 RespondToDelegation")
        if decision.subtask_id != step.subtask_id:
            raise DecisionValidationError("RespondToDelegation.subtask_id 必须匹配当前子任务")
        if step.assignee_id != context.agent_id:
            raise DecisionValidationError("只能回应分配给自己的子任务")
        return

    if isinstance(decision, RespondToDelegation):
        raise DecisionValidationError("仅 proposed 状态可 RespondToDelegation")

    if isinstance(decision, Delegate):
        allowed = _collaborator_ids(context)
        if decision.assignee_id not in allowed:
            raise DecisionValidationError(f"不能委派给未知 Agent: {decision.assignee_id}")
        siblings = {row.subtask_id for row in context.subtasks
                    if row.task_id == step.task_id and row.parent_subtask_id == step.subtask_id}
        if len(set(decision.depends_on)) != len(decision.depends_on) or not set(decision.depends_on) <= siblings:
            raise DecisionValidationError(
                f"depends_on只能填写当前任务中由本步骤委派的已有子任务subtask_id，"
                f"不能使用Agent编号、根任务编号或前序任务编号。可用编号：{sorted(siblings)}；"
                "没有依赖时使用[]。")
        if decision.revises_subtask_id is not None:
            if step is None:
                raise DecisionValidationError("无 active_subtask 时不能使用 revises_subtask_id")
            prior = next(
                (row for row in context.subtasks if row.subtask_id == decision.revises_subtask_id),
                None,
            )
            if (
                prior is None
                or prior.parent_subtask_id != step.subtask_id
                or prior.status != "changes_requested"
                or tuple(decision.depends_on) != tuple(prior.depends_on)
            ):
                raise DecisionValidationError(
                    "revises_subtask_id 仅可修改 status=changes_requested 且依赖相同的直接子任务；"
                    "否则请新建委派并省略 revises_subtask_id"
                )
        return

    if isinstance(decision, CallTool):
        tools = _tool_map(context)
        if decision.name not in tools:
            raise DecisionValidationError(f"工具未授权或不存在: {decision.name}")
        validate_arguments_against_schema(decision.arguments, tools[decision.name].input_schema)
        return

    if isinstance(decision, AskHuman):
        allowed_chats = {c.conversation_id for c in context.conversations}
        if decision.conversation_id not in allowed_chats:
            raise DecisionValidationError("AskHuman.conversation_id 不在可见会话中")
        humans = {
            p.participant_id
            for chat in context.conversations
            for p in chat.participants
            if p.kind == "human"
        }
        if decision.recipient_id not in humans:
            raise DecisionValidationError("AskHuman.recipient_id 不是可见人类参与者")
        return

    if isinstance(decision, Finish):
        known = _known_artifacts(context)
        for artifact in decision.artifacts:
            if artifact.artifact_id not in known:
                raise DecisionValidationError(f"禁止伪造产物: {artifact.artifact_id}")
            owner, name, media = known[artifact.artifact_id]
            if (
                artifact.owner_agent_id != owner
                or artifact.name != name
                or artifact.media_type != media
            ):
                raise DecisionValidationError("Finish.artifacts 必须与已知产物元数据一致")
        if (
            decision.outcome == "completed"
            and _claims_side_effect(decision.summary)
            and not _has_side_effect_evidence(context)
        ):
            raise DecisionValidationError(
                "声称已完成文件/代码/Git 等副作用，但缺少工具成功或产物证据"
            )
        return

    if isinstance(decision, (SendMessage, SendDirectMessage)):
        return

    raise DecisionValidationError(f"不支持的决策类型: {type(decision).__name__}")


def _fallback_chat(context: AgentContext) -> AgentDecision:
    group = next((c for c in context.conversations if c.kind == "group"), None)
    chat = group or (context.conversations[0] if context.conversations else None)
    if chat is None:
        # 极端情况：无会话信息时仍尽量给出可投递动作结构；A 侧会校验
        return SendMessage("unknown", f"{context.agent_id}暂时无法回复。")
    return SendMessage(chat.conversation_id, f"{context.agent_id}已收到，但暂时无法生成可靠回复。")


def _fallback_proposed(context: AgentContext) -> RespondToDelegation:
    assert context.active_subtask is not None
    return RespondToDelegation(
        context.active_subtask.subtask_id,
        "request_changes",
        note="Unable to evaluate the task assignment reliably after repeated parse/validation failures.",
    )


def _looks_like_repeat(context: AgentContext, decision: AgentDecision) -> bool:
    if not context.tool_records or not isinstance(decision, CallTool):
        return False
    last = context.tool_records[-1]
    return (
        last.request.tool_name == decision.name
        and last.request.arguments == decision.arguments
        and last.result.status in {"failed", "denied"}
    )


@dataclass
class DeepSeekAgentService:
    """真实/可注入 LLM 的 AgentService 实现。

    组装示例（先写入角色，再交给 A 的 workflow；goal 仍走 start_task）：
      agents = DeepSeekAgentService()
      agents.configure_agents(roles, coordinator_id="lead")
      workflow = create_workflow(agents, local, memory, external)
      # start_task(..., goal=老师任务文本, coordinator_id=agents.get_pack().coordinator_id)
    """

    llm: LLMClient | None = None
    max_retries: int = 2
    pack: ScenarioPack = field(default_factory=lambda: DEFAULT_PACK)
    decision_trace: list[dict[str, Any]] = field(default_factory=list)
    strict: bool = False

    def get_pack(self) -> ScenarioPack:
        return self.pack

    def load_pack(self, pack: ScenarioPack) -> None:
        """用已构造的 ScenarioPack 替换当前角色组。"""
        self.pack = pack

    def configure_agents(
        self,
        roles: Sequence[RoleConfig],
        *,
        coordinator_id: str,
        scenario_id: str = "custom",
        title: str = "custom",
    ) -> ScenarioPack:
        """写入用户/测试提供的角色定义，返回生效的 pack。"""
        pack = ScenarioPack.from_roles(
            roles,
            coordinator_id=coordinator_id,
            scenario_id=scenario_id,
            title=title,
        )
        self.pack = pack
        return pack

    def list_agents(self) -> tuple[AgentSpec, ...]:
        return self.pack.specs()

    def compose_task_outcome_summary(
        self,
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
        """生成 Task1 结构化成果摘要，供 A 注入同场景 Task2 的 goal / memories。"""
        return compose_task_outcome_summary(
            goal=goal,
            task_status=task_status,
            finish_summary=finish_summary,
            subtasks=subtasks,
            artifacts=artifacts,
            tool_records=tool_records,
            messages=messages,
            human_replies=human_replies,
        )

    def _client(self) -> LLMClient:
        if self.llm is not None:
            return self.llm
        return DeepSeekClient.from_env()

    def decide(self, context: AgentContext) -> AgentDecision:
        messages = build_messages(context, self.pack)
        last_error = "unknown"
        client = self._client()

        for attempt in range(self.max_retries + 1):
            attempt_messages = list(messages)
            if attempt > 0:
                attempt_messages.append(
                    {
                        "role": "user",
                        "content": (
                            "上一次输出无效："
                            f"{last_error}。请重新输出一个合法的单一 JSON 动作，不要附加说明。"
                        ),
                    }
                )
            try:
                raw = client.chat(attempt_messages)
                decision = parse_decision(raw)
                if _looks_like_repeat(context, decision):
                    raise DecisionValidationError("检测到对失败工具的无进展重复调用，请改选其他动作")
                validate_decision(context, decision)
                self.decision_trace.append(
                    {
                        "agent_id": context.agent_id,
                        "attempt": attempt,
                        "raw": raw,
                        "decision": type(decision).__name__,
                        "ok": True,
                    }
                )
                return decision
            except (ParseError, DecisionValidationError, LLMError) as exc:
                last_error = str(exc)
                self.decision_trace.append(
                    {
                        "agent_id": context.agent_id,
                        "attempt": attempt,
                        "error": last_error,
                        "ok": False,
                    }
                )

        if self.strict:
            raise LLMError(f"真实模型决策失败：{last_error}")
        return self._safe_fallback(context, last_error)

    def _safe_fallback(self, context: AgentContext, reason: str) -> AgentDecision:
        if is_chat_context(context):
            return _fallback_chat(context)
        step = context.active_subtask
        if step is not None and step.status == "proposed":
            return _fallback_proposed(context)
        if step is None and (context.task_id is not None or context.goal is not None):
            # 残缺任务上下文：优先向可见会话澄清，而不是误当聊天或谎报完成
            group = next((c for c in context.conversations if c.kind == "group"), None)
            chat = group or (context.conversations[0] if context.conversations else None)
            human = None
            if chat is not None:
                human = next((p.participant_id for p in chat.participants if p.kind == "human"), None)
            if chat is not None and human is not None:
                return AskHuman(
                    chat.conversation_id,
                    human,
                    f"当前任务上下文不完整，无法可靠决策。原因：{reason}",
                )
            return Finish("failed", f"任务上下文不完整，无法继续：{reason}")
        # 有进行中的子任务时优先挂起问人，避免把整任务标 failed
        group = next((c for c in context.conversations if c.kind == "group"), None)
        chat = group or (context.conversations[0] if context.conversations else None)
        if chat is not None:
            human = next((p.participant_id for p in chat.participants if p.kind == "human"), None)
            if human is not None:
                return AskHuman(
                    chat.conversation_id,
                    human,
                    f"无法生成合法决策，需要你协助确认下一步。原因：{reason}",
                )
        return Finish("failed", f"无法生成合法决策：{reason}")


def create_agent_service(
    use_fake: bool = False,
    fake: FakeLLM | None = None,
    pack: ScenarioPack | None = None,
) -> DeepSeekAgentService:
    """工厂：测试可注入 FakeLLM；正式环境默认 DeepSeek。可选传入已配置的 pack。"""
    kwargs: dict[str, Any] = {}
    if pack is not None:
        kwargs["pack"] = pack
    if use_fake:
        return DeepSeekAgentService(llm=fake or FakeLLM(), **kwargs)
    return DeepSeekAgentService(**kwargs)
