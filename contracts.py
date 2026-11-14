"""跨模块共用的数据。各模块通过这些类型交接。"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Union


# 工具参数、结果和评测规则使用可序列化数据。
JSONValue = Union[None, bool, int, float, str, list["JSONValue"], dict[str, "JSONValue"]]
TaskStatus = Literal[
    "running", "waiting_for_user", "completed", "partial", "failed", "cancelled"
]
StepStatus = Literal[
    "proposed", "accepted", "changes_requested", "running", "waiting",
    "completed", "partial", "failed", "declined", "cancelled",
]
ToolStatus = Literal["succeeded", "failed", "denied", "unknown"]


@dataclass(frozen=True)
class Participant:
    # A校验会话成员，按身份区分用户和Agent。
    participant_id: str
    kind: Literal["human", "agent"]


@dataclass(frozen=True)
class Conversation:
    # workflow/engine.py:Workflow.open_conversation(...)将conversation返回给main.py:run(...)或evaluation/service.py:Evaluator.run_suite(...)。
    conversation_id: str
    kind: Literal["group", "direct"]
    participants: tuple[Participant, ...]


@dataclass(frozen=True)
class Message:
    # workflow/engine.py:Workflow.send_message(...)、workflow/engine.py:Workflow.read_messages(...)和Workflow.advance_chat(...)将消息返回给main.py:run(...)。可见消息也随context传给agents/decision.py:AgentService.decide(...)。
    message_id: str
    conversation_id: str
    sender_id: str
    text: str
    task_id: str | None = None


@dataclass(frozen=True)
class AgentSpec:
    # agents/decision.py:AgentService.list_agents(...)将agents返回给workflow/engine.py:Workflow.run_until_blocked(...)，并用于Workflow.start_task(...)的成员校验。
    agent_id: str
    role: str
    capabilities: tuple[str, ...]


@dataclass(frozen=True)
class ArtifactRef:
    # local_tools/workspace.py:LocalTools.execute(...)或external_tools/service.py:ExternalTools.execute(...)随result.artifacts将产物引用交给workflow/engine.py:Workflow.run_until_blocked(...)。读取权限由C核验。
    artifact_id: str
    owner_agent_id: str
    name: str
    media_type: str


@dataclass(frozen=True)
class Subtask:
    # workflow/engine.py:Workflow.run_until_blocked(...)根据委派和应答维护子任务，将其随context送给agents/decision.py:AgentService.decide(...)。
    subtask_id: str
    task_id: str
    parent_subtask_id: str | None
    delegator_id: str
    assignee_id: str
    goal: str
    depends_on: tuple[str, ...]
    status: StepStatus
    negotiation_note: str | None = None
    summary: str | None = None
    artifacts: tuple[ArtifactRef, ...] = ()


@dataclass(frozen=True)
class ToolSpec:
    # local_tools/workspace.py:LocalTools.list_tools(...)和external_tools/service.py:ExternalTools.list_tools(...)将工具说明返回给workflow/engine.py:Workflow.run_until_blocked(...)，由该函数筛选后随context交给agents/decision.py:AgentService.decide(...)。
    name: str
    description: str
    input_schema: dict[str, JSONValue]
    requires_approval: bool


@dataclass(frozen=True)
class ToolRequest:
    # workflow/engine.py:Workflow.run_until_blocked(...)将CallTool组装为request，发送到local_tools/workspace.py:LocalTools.execute(...)或external_tools/service.py:ExternalTools.execute(...)。
    task_id: str
    subtask_id: str
    action_id: str
    agent_id: str
    tool_name: str
    arguments: dict[str, JSONValue]


@dataclass(frozen=True)
class ToolResult:
    # local_tools/workspace.py:LocalTools.execute(...)或external_tools/service.py:ExternalTools.execute(...)将result连同原task_id、action_id返回给workflow/engine.py:Workflow.run_until_blocked(...)。
    task_id: str
    action_id: str
    status: ToolStatus
    data: dict[str, JSONValue]
    artifacts: tuple[ArtifactRef, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class ToolRecord:
    # workflow/engine.py:Workflow.run_until_blocked(...)将请求、结果与时间记入记录，随outcome交给local_tools/memory.py:MemoryService.learn(...)，随run交给evaluation/service.py:Evaluator.evaluate_case(...)。
    # started_at为None表示操作被拒绝或因校验失败未执行。
    request: ToolRequest
    result: ToolResult
    started_at: datetime | None
    finished_at: datetime


@dataclass(frozen=True)
class HumanRequest:
    # workflow/engine.py:Workflow.run_until_blocked(...)随update.pending_requests将问题返回给main.py:run(...)或evaluation/service.py:Evaluator.run_suite(...)。
    task_id: str
    subtask_id: str
    request_id: str
    conversation_id: str
    recipient_id: str
    kind: Literal["clarification", "approval"]
    prompt: str
    # 授权问题向用户展示action_id，原始请求快照只由A保存。
    action_id: str | None = None


@dataclass(frozen=True)
class HumanReply:
    # main.py:run(...)或evaluation/service.py:Evaluator.run_suite(...)将reply发送到workflow/engine.py:Workflow.submit_reply(...)。
    task_id: str
    request_id: str
    conversation_id: str
    sender_id: str
    kind: Literal["answer", "approve", "reject", "cancel"]
    text: str | None = None


@dataclass(frozen=True)
class MemoryEntry:
    # local_tools/memory.py:MemoryService.recall(...)将memories返回给workflow/engine.py:Workflow.run_until_blocked(...)，由后者随context交给agents/decision.py:AgentService.decide(...)。
    memory_id: str
    agent_id: str
    source_task_id: str
    lesson: str


@dataclass(frozen=True)
class MemoryUpdate:
    # local_tools/memory.py:MemoryService.learn(...)将memory_update返回给workflow/engine.py:Workflow.run_until_blocked(...)，结果随run交给evaluation/service.py:Evaluator.evaluate_case(...)。
    agent_id: str
    task_id: str
    changed_memory_ids: tuple[str, ...]
    summary: str


@dataclass(frozen=True)
class AgentOutcome:
    # workflow/engine.py:Workflow.run_until_blocked(...)将该Agent可见的执行结果outcome发送到local_tools/memory.py:MemoryService.learn(...)。
    task_id: str
    agent_id: str
    goal: str
    task_status: TaskStatus
    subtasks: tuple[Subtask, ...]
    tool_records: tuple[ToolRecord, ...]
    memory_ids_recalled: tuple[str, ...]
    summary: str | None
    error: str | None


@dataclass(frozen=True)
class AgentContext:
    # workflow/engine.py:Workflow.run_until_blocked(...)或workflow/engine.py:Workflow.advance_chat(...)将context发送到agents/decision.py:AgentService.decide(...)。
    # 普通聊天时task_id、goal、active_subtask为None。
    task_id: str | None
    goal: str | None
    agent_id: str
    active_subtask: Subtask | None
    # A将当前可用产物交给B，包含已经授权交接的文件。
    artifacts: tuple[ArtifactRef, ...]
    conversations: tuple[Conversation, ...]
    visible_messages: tuple[Message, ...]
    collaborators: tuple[AgentSpec, ...]
    tools: tuple[ToolSpec, ...]
    subtasks: tuple[Subtask, ...]
    tool_records: tuple[ToolRecord, ...]
    # 只包含交给该Agent的请求和匹配的答复，便于恢复时识别提问内容。
    human_replies: tuple[tuple[HumanRequest, HumanReply], ...]
    memories: tuple[MemoryEntry, ...]


@dataclass(frozen=True)
class SendMessage:
    # agents/decision.py:AgentService.decide(...)返回SendMessage给workflow/engine.py:Workflow.run_until_blocked(...)或workflow/engine.py:Workflow.advance_chat(...)，后者按conversation_id转发text。
    conversation_id: str
    text: str


@dataclass(frozen=True)
class SendDirectMessage:
    # agents/decision.py:AgentService.decide(...)返回SendDirectMessage给workflow/engine.py:Workflow.run_until_blocked(...)或workflow/engine.py:Workflow.advance_chat(...)，后者按human_id查找或创建私聊并转发text。
    human_id: str
    text: str


@dataclass(frozen=True)
class Delegate:
    # agents/decision.py:AgentService.decide(...)返回Delegate给workflow/engine.py:Workflow.run_until_blocked(...)，后者创建子任务并交给assignee_id对应的Agent。
    assignee_id: str
    goal: str
    depends_on: tuple[str, ...] = ()
    revises_subtask_id: str | None = None


@dataclass(frozen=True)
class RespondToDelegation:
    # agents/decision.py:AgentService.decide(...)返回RespondToDelegation给workflow/engine.py:Workflow.run_until_blocked(...)，后者把response和note交回委派者。
    subtask_id: str
    response: Literal["accept", "decline", "request_changes"]
    note: str = ""


@dataclass(frozen=True)
class CallTool:
    # agents/decision.py:AgentService.decide(...)返回CallTool给workflow/engine.py:Workflow.run_until_blocked(...)，后者组装request并检查是否需要授权。
    name: str
    arguments: dict[str, JSONValue]
    approval_prompt: str | None = None


@dataclass(frozen=True)
class AskHuman:
    # agents/decision.py:AgentService.decide(...)返回AskHuman给workflow/engine.py:Workflow.run_until_blocked(...)，后者把问题放入update.pending_requests。
    conversation_id: str
    recipient_id: str
    question: str


@dataclass(frozen=True)
class Finish:
    # agents/decision.py:AgentService.decide(...)返回Finish给workflow/engine.py:Workflow.run_until_blocked(...)，后者将子任务结果交给委派者，或生成根任务的最终输出。
    outcome: Literal["completed", "partial", "failed"]
    summary: str
    artifacts: tuple[ArtifactRef, ...] = ()


# agents/decision.py · decide返回一次动作，A按具体类型处理。
AgentDecision = Union[
    SendMessage, SendDirectMessage, Delegate, RespondToDelegation, CallTool, AskHuman, Finish,
]


@dataclass(frozen=True)
class TaskUpdate:
    # workflow/engine.py:Workflow.start_task(...)、workflow/engine.py:Workflow.run_until_blocked(...)或workflow/engine.py:Workflow.submit_reply(...)将update返回给main.py:run(...)或evaluation/service.py:Evaluator.run_suite(...)。
    task_id: str
    status: TaskStatus
    pending_requests: tuple[HumanRequest, ...]
    summary: str | None
    artifacts: tuple[ArtifactRef, ...]


@dataclass(frozen=True)
class TaskRun:
    # workflow/engine.py:Workflow.get_run(...)将run返回给evaluation/service.py:Evaluator.run_suite(...)，由该函数传入evaluation/service.py:Evaluator.evaluate_case(...)。
    task_id: str
    goal: str
    status: TaskStatus
    assigned_at: datetime
    final_output_at: datetime | None
    ended_at: datetime | None
    human_wait_seconds: float
    # A只提供评测获准使用的会话证据。私聊内容按权限过滤。
    messages: tuple[Message, ...]
    subtasks: tuple[Subtask, ...]
    tool_records: tuple[ToolRecord, ...]
    artifacts: tuple[ArtifactRef, ...]
    summary: str | None
    error: str | None
    recalled_memory_ids: tuple[str, ...]
    memory_updates: tuple[MemoryUpdate, ...]
    memory_errors: tuple[str, ...]
