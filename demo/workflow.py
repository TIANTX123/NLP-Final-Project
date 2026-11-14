"""实现Workflow接口，在内存中推进任务并保留交接记录。"""

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from uuid import uuid4
from copy import deepcopy

from agents.decision import AgentService
from contracts import (
    AgentContext, AgentOutcome, ArtifactRef, AskHuman, CallTool, Conversation,
    Delegate, Finish, HumanReply, HumanRequest, MemoryUpdate, Message, Participant,
    RespondToDelegation, SendDirectMessage, SendMessage, Subtask, TaskRun, TaskStatus,
    TaskUpdate, ToolRecord, ToolRequest, ToolResult,
)
from external_tools.service import ExternalTools
from local_tools.memory import MemoryService
from local_tools.workspace import LocalTools
from workflow.engine import Workflow


FINISHED_STEPS = {"completed", "partial", "failed", "declined", "cancelled"}
FINISHED_TASKS = {"completed", "partial", "failed", "cancelled"}


def now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Waiting:
    question: HumanRequest
    since: datetime
    action: ToolRequest | None = None


@dataclass
class RunState:
    goal: str
    group_id: str
    user_id: str
    root_id: str
    assigned_at: datetime = field(default_factory=now)
    status: TaskStatus = "running"
    steps: dict[str, Subtask] = field(default_factory=dict)
    operations: list[ToolRecord] = field(default_factory=list)
    waiting: dict[str, Waiting] = field(default_factory=dict)
    approved: dict[str, ToolRequest] = field(default_factory=dict)
    replies: list[tuple[HumanRequest, HumanReply]] = field(default_factory=list)
    recalls: dict[str, set[str]] = field(default_factory=dict)
    memory_updates: list[MemoryUpdate] = field(default_factory=list)
    memory_errors: list[str] = field(default_factory=list)
    final_output_at: datetime | None = None
    ended_at: datetime | None = None
    human_wait_seconds: float = 0.0
    error: str | None = None


class DemoWorkflow(Workflow):
    def __init__(
        self, agents: AgentService, local_tools: LocalTools,
        memory: MemoryService, external_tools: ExternalTools,
    ) -> None:
        self.agents = agents
        self.local = local_tools
        self.memory = memory
        self.external = external_tools
        self.directory = {agent.agent_id: agent for agent in agents.list_agents()}
        self.conversations: dict[str, Conversation] = {}
        self.messages: list[Message] = []
        self.runs: dict[str, RunState] = {}
        self.chat_cursor: dict[str, str] = {}
        specs = [(spec, self.local) for spec in self.local.list_tools()]
        specs += [(spec, self.external) for spec in self.external.list_tools()]
        self.tools = {spec.name: (spec, service) for spec, service in specs}
        if len(self.tools) != len(specs):
            raise ValueError("工具名称重复。")

    def _member(self, conversation_id: str, member_id: str) -> Participant:
        conversation = self.conversations.get(conversation_id)
        if conversation is not None:
            for member in conversation.participants:
                if member.participant_id == member_id:
                    return member
        raise PermissionError("该身份无权访问此会话。")

    def open_conversation(self, creator_id, kind, participants) -> Conversation:
        ids = {member.participant_id for member in participants}
        humans = {member.participant_id for member in participants if member.kind == "human"}
        agents = {member.participant_id for member in participants if member.kind == "agent"}
        if (
            len(ids) != len(participants) or ids != humans | agents or creator_id not in ids
            or not agents <= self.directory.keys() or humans & self.directory.keys()
            or kind not in {"group", "direct"}
            or (kind == "direct" and (len(humans) != 1 or len(agents) != 1))
            or (kind == "group" and (not humans or len(agents) < 2))
        ):
            raise ValueError("会话类型或成员不符合约定。")
        conversation = Conversation(uuid4().hex, kind, participants)
        self.conversations[conversation.conversation_id] = conversation
        return conversation

    def direct_conversation(self, human_id: str, agent_id: str) -> Conversation:
        members = {Participant(human_id, "human"), Participant(agent_id, "agent")}
        for chat in self.conversations.values():
            if chat.kind == "direct" and set(chat.participants) == members:
                return chat
        return self.open_conversation(
            human_id, "direct", (Participant(human_id, "human"), Participant(agent_id, "agent"))
        )

    def send_message(self, conversation_id, sender_id, text, task_id=None) -> Message:
        self._member(conversation_id, sender_id)
        if not text.strip():
            raise ValueError("消息不能为空。")
        if task_id is not None:
            run = self.runs[task_id]
            if conversation_id != run.group_id:
                self._member(conversation_id, run.user_id)
                if self.conversations[conversation_id].kind != "direct":
                    raise PermissionError("任务只能关联原会话或任务用户的私聊。")
                for member in self.conversations[conversation_id].participants:
                    self._member(run.group_id, member.participant_id)
        message = Message(uuid4().hex, conversation_id, sender_id, text, task_id)
        self.messages.append(message)
        return message

    def read_messages(self, conversation_id, viewer_id) -> tuple[Message, ...]:
        self._member(conversation_id, viewer_id)
        return tuple(message for message in self.messages if message.conversation_id == conversation_id)

    def _agent_ids(self, conversation_id: str) -> tuple[str, ...]:
        return tuple(
            member.participant_id for member in self.conversations[conversation_id].participants
            if member.kind == "agent"
        )

    def _context(self, agent_id: str, conversation_id: str, step: Subtask | None = None) -> AgentContext:
        run = self.runs[step.task_id] if step else None
        # 先按会话成员过滤，再将context交给agents/decision.py:AgentService.decide。
        conversations = tuple(
            chat for chat in self.conversations.values()
            if any(member.participant_id == agent_id for member in chat.participants)
            and (chat.conversation_id == conversation_id or (run and chat.kind == "direct"
                and Participant(run.user_id, "human") in chat.participants))
        )
        conversation_ids = {chat.conversation_id for chat in conversations}
        visible_messages = tuple(
            message for message in self.messages
            if message.conversation_id in conversation_ids
            and message.task_id in (None, step.task_id if step else None)
        )
        subtasks = tuple(
            item for item in run.steps.values() if agent_id in (item.assignee_id, item.delegator_id)
        ) if run else ()
        records = tuple(
            item for item in run.operations if item.request.agent_id == agent_id
        ) if run else ()
        replies = tuple(
            pair for pair in run.replies if run.steps[pair[0].subtask_id].assignee_id == agent_id
        ) if run else ()
        memories = self.memory.recall(agent_id, step.goal) if step else ()
        if run:
            run.recalls.setdefault(agent_id, set()).update(entry.memory_id for entry in memories)
        return AgentContext(
            step.task_id if step else None, run.goal if run else None, agent_id, step,
            tuple(dict.fromkeys(
                artifact for record in records for artifact in record.result.artifacts
                if artifact.owner_agent_id == agent_id
            )),
            conversations, visible_messages,
            tuple(self.directory[key] for key in self._agent_ids(conversation_id)),
            tuple(spec for spec, _ in self.tools.values()), subtasks, records, replies, memories,
        )

    def _post(self, decision, agent_id: str, task_id: str | None) -> None:
        if isinstance(decision, SendDirectMessage):
            if task_id is not None and decision.human_id != self.runs[task_id].user_id:
                raise PermissionError("只能私聊当前任务的用户。")
            conversation_id = self.direct_conversation(decision.human_id, agent_id).conversation_id
        else:
            conversation_id = decision.conversation_id
        self.send_message(conversation_id, agent_id, decision.text, task_id)

    def advance_chat(self, conversation_id, user_id) -> tuple[Message, ...]:
        if self._member(conversation_id, user_id).kind != "human":
            raise PermissionError("请由用户推进会话。")
        latest = next((
            message for message in reversed(self.read_messages(conversation_id, user_id))
            if message.sender_id == user_id and message.task_id is None
        ), None)
        if latest is None or self.chat_cursor.get(conversation_id) == latest.message_id:
            return ()
        first = len(self.messages)
        self.chat_cursor[conversation_id] = latest.message_id
        for agent_id in self._agent_ids(conversation_id):
            decision = self.agents.decide(self._context(agent_id, conversation_id))
            if isinstance(decision, SendDirectMessage) and decision.human_id != user_id:
                raise PermissionError("私聊接收人不在当前聊天请求中。")
            if isinstance(decision, (SendMessage, SendDirectMessage)):
                self._post(decision, agent_id, None)
        return tuple(
            message for message in self.messages[first:]
            if Participant(user_id, "human") in self.conversations[message.conversation_id].participants
        )

    def start_task(self, conversation_id, user_id, goal, coordinator_id) -> TaskUpdate:
        if (self._member(conversation_id, user_id).kind != "human"
                or coordinator_id not in self._agent_ids(conversation_id)
                or not goal.strip()):
            raise ValueError("任务缺少目标或有效成员。")
        task_id, root_id = uuid4().hex, uuid4().hex
        root = Subtask(root_id, task_id, None, user_id, coordinator_id, goal, (), "accepted")
        self.runs[task_id] = RunState(goal, conversation_id, user_id, root_id, steps={root_id: root})
        self.send_message(conversation_id, user_id, goal, task_id)
        return self._update(task_id, user_id)

    def _update(self, task_id: str, user_id: str) -> TaskUpdate:
        run = self.runs[task_id]
        self._member(run.group_id, user_id)
        root = run.steps[run.root_id]
        return TaskUpdate(
            task_id, run.status, tuple(
                waiting.question for waiting in run.waiting.values()
                if waiting.question.recipient_id == user_id
            ), root.summary, root.artifacts,
        )

    def _record(self, run: RunState, request: ToolRequest, result: ToolResult, started=None) -> None:
        run.operations.append(ToolRecord(request, result, started, now()))

    def _execute(self, run: RunState, request: ToolRequest) -> None:
        started = now()
        _, service = self.tools[request.tool_name]
        try:
            if service is self.local:
                result = self.local.execute(request)
            else:
                workspace = self.local.workspace_for(request.agent_id)
                result = self.external.execute(request, workspace)
            if (result.task_id, result.action_id) != (request.task_id, request.action_id):
                raise ValueError("工具返回的任务或操作编号不匹配。")
        except (OSError, ValueError) as error:
            result = ToolResult(request.task_id, request.action_id, "failed", {}, error=str(error))
        self._record(run, request, result, started)

    def _wait(self, run: RunState, step: Subtask, conversation_id, prompt, action=None) -> None:
        self._member(conversation_id, run.user_id)
        self._member(conversation_id, step.assignee_id)
        if conversation_id != run.group_id and self.conversations[conversation_id].kind != "direct":
            raise PermissionError("提问必须关联原会话或指定私聊。")
        question = HumanRequest(
            step.task_id, step.subtask_id, uuid4().hex, conversation_id, run.user_id,
            "approval" if action else "clarification", prompt, action.action_id if action else None,
        )
        run.waiting[question.request_id] = Waiting(question, now(), action)
        run.steps[step.subtask_id] = replace(step, status="waiting")
        self.send_message(conversation_id, step.assignee_id, prompt, step.task_id)

    def _call(self, run: RunState, step: Subtask, decision: CallTool) -> None:
        request = ToolRequest(
            step.task_id, step.subtask_id, uuid4().hex, step.assignee_id,
            decision.name, deepcopy(decision.arguments),
        )
        entry = self.tools.get(request.tool_name)
        if entry is None or not self._valid_arguments(entry[0].input_schema, request.arguments):
            self._record(run, request, ToolResult(
                request.task_id, request.action_id, "failed", {}, error="工具名或参数无效。",
            ))
            return
        if entry[0].requires_approval:
            self._wait(run, step, run.group_id, f"是否批准 {request.tool_name} {request.arguments}？", request)
        else:
            self._execute(run, request)

    @staticmethod
    def _valid_arguments(schema, arguments) -> bool:
        # 模拟工具的参数表仅声明必填字符串字段。
        properties = schema["properties"]
        return (
            set(schema["required"]) <= arguments.keys() <= properties.keys()
            and all(isinstance(value, str) for value in arguments.values())
        )

    def _delegate(self, run: RunState, step: Subtask, decision: Delegate) -> None:
        if decision.assignee_id not in self._agent_ids(run.group_id):
            raise ValueError("接手Agent不属于任务会话。")
        # 依赖只指向已存在的同级子任务。修改时保留同一编号与依赖，避免引入环。
        siblings = {
            row.subtask_id: row for row in run.steps.values()
            if row.parent_subtask_id == step.subtask_id
        }
        if not set(decision.depends_on) <= siblings.keys():
            raise ValueError("依赖必须指向同一父任务下的已有子任务。")
        if decision.revises_subtask_id is not None:
            prior = siblings.get(decision.revises_subtask_id)
            if (prior is None or prior.status != "changes_requested"
                    or decision.depends_on != prior.depends_on):
                raise ValueError("只能修改正在协商且依赖相同的子任务。")
            child = replace(prior, goal=decision.goal, assignee_id=decision.assignee_id,
                            status="proposed", negotiation_note=None)
        else:
            child = Subtask(
                uuid4().hex, step.task_id, step.subtask_id, step.assignee_id,
                decision.assignee_id, decision.goal, decision.depends_on, "proposed",
            )
        run.steps[child.subtask_id] = child
        self.send_message(run.group_id, step.assignee_id, f"委派给 {child.assignee_id}：{child.goal}", step.task_id)

    def _handle(self, run: RunState, step: Subtask, decision) -> None:
        if step.status == "proposed" and not isinstance(decision, RespondToDelegation):
            raise ValueError("接手方须先答复委派。")
        if isinstance(decision, (SendMessage, SendDirectMessage)):
            self._post(decision, step.assignee_id, step.task_id)
        elif isinstance(decision, Delegate):
            self._delegate(run, step, decision)
        elif isinstance(decision, RespondToDelegation):
            if step.status != "proposed" or decision.subtask_id != step.subtask_id:
                raise ValueError("答复未对应待协商的子任务。")
            status = {"accept": "accepted", "decline": "declined", "request_changes": "changes_requested"}[decision.response]
            run.steps[step.subtask_id] = replace(step, status=status, negotiation_note=decision.note)
            self.send_message(run.group_id, step.assignee_id, f"{decision.response}：{decision.note}", step.task_id)
        elif isinstance(decision, CallTool):
            self._call(run, step, decision)
        elif isinstance(decision, AskHuman):
            if decision.recipient_id != run.user_id:
                raise PermissionError("该用户不是此任务的提问对象。")
            self._wait(run, step, decision.conversation_id, decision.question)
        elif isinstance(decision, Finish):
            if any(row.parent_subtask_id == step.subtask_id and row.status not in FINISHED_STEPS
                   for row in run.steps.values()):
                raise ValueError("还有未结束的子任务。")
            allowed = {
                artifact for record in run.operations if record.request.agent_id == step.assignee_id
                for artifact in record.result.artifacts
            } | {
                artifact for row in run.steps.values() if row.parent_subtask_id == step.subtask_id
                for artifact in row.artifacts
            }
            if not set(decision.artifacts) <= allowed:
                raise PermissionError("产物未授权给此步骤。")
            if step.subtask_id == run.root_id and decision.outcome == "failed":
                run.error = decision.summary
            run.steps[step.subtask_id] = replace(
                step, status=decision.outcome, summary=decision.summary, artifacts=decision.artifacts,
            )
        else:
            raise ValueError("无法处理Agent动作。")

    def _next_step(self, run: RunState) -> Subtask | None:
        for step in reversed(tuple(run.steps.values())):
            if step.status not in {"proposed", "accepted", "running"}:
                continue
            if step.status != "proposed" and any(
                run.steps[key].status not in FINISHED_STEPS for key in step.depends_on
            ):
                continue
            children = [row for row in run.steps.values() if row.parent_subtask_id == step.subtask_id]
            # 子任务等待用户时，其他可运行的子任务仍可推进。
            if any(row.status not in FINISHED_STEPS | {"changes_requested"} for row in children):
                continue
            return step
        return None

    def _finish(self, task_id: str, run: RunState, status: TaskStatus) -> None:
        run.status = status
        run.ended_at = now()
        if run.steps[run.root_id].summary is not None:
            run.final_output_at = run.ended_at
        for agent_id in sorted({step.assignee_id for step in run.steps.values()}):
            outcome = AgentOutcome(
                task_id, agent_id, run.goal, status,
                tuple(step for step in run.steps.values() if step.assignee_id == agent_id),
                tuple(record for record in run.operations if record.request.agent_id == agent_id),
                tuple(sorted(run.recalls.get(agent_id, set()))),
                next((step.summary for step in run.steps.values()
                      if step.assignee_id == agent_id and step.summary), None),
                run.error if agent_id == run.steps[run.root_id].assignee_id else None,
            )
            try:
                run.memory_updates.append(self.memory.learn(outcome))
            except (OSError, ValueError) as error:
                run.memory_errors.append(f"{agent_id}: {error}")

    def run_until_blocked(self, task_id, user_id) -> TaskUpdate:
        run = self.runs[task_id]
        if self._member(run.group_id, user_id).kind != "human":
            raise PermissionError("请由用户推进任务。")
        if run.status in FINISHED_TASKS:
            return self._update(task_id, user_id)
        run.status = "running"
        for _ in range(100):
            step = self._next_step(run)
            if step is None:
                if run.waiting:
                    run.status = "waiting_for_user"
                else:
                    run.error = "任务没有可推进的步骤。"
                    self._finish(task_id, run, "failed")
                return self._update(task_id, user_id)
            if step.status == "accepted":
                step = replace(step, status="running")
                run.steps[step.subtask_id] = step
            action = run.approved.pop(step.subtask_id, None)
            if action is not None:
                self._execute(run, action)
                continue
            try:
                decision = self.agents.decide(self._context(step.assignee_id, run.group_id, step))
                self._handle(run, step, decision)
            except (OSError, ValueError, KeyError) as error:
                run.steps[step.subtask_id] = replace(step, status="failed", summary=str(error))
                if step.subtask_id == run.root_id:
                    run.error = str(error)
            root = run.steps[run.root_id]
            if root.status in {"completed", "partial", "failed"}:
                self._finish(task_id, run, root.status)
                return self._update(task_id, user_id)
        run.error = "本次模拟超过最大推进步数。"
        self._finish(task_id, run, "failed")
        return self._update(task_id, user_id)

    def submit_reply(self, reply: HumanReply) -> TaskUpdate:
        run = self.runs[reply.task_id]
        pending = run.waiting.get(reply.request_id)
        if pending is None or run.status in FINISHED_TASKS:
            raise ValueError("请求不存在或已处理。")
        question = pending.question
        if (reply.sender_id, reply.conversation_id) != (question.recipient_id, question.conversation_id):
            raise PermissionError("答复人与原请求不匹配。")
        allowed = {"approve", "reject", "cancel"} if pending.action else {"answer", "cancel"}
        if reply.kind not in allowed or (reply.kind == "answer" and not (reply.text or "").strip()):
            raise ValueError("答复类型或内容无效。")
        del run.waiting[reply.request_id]
        run.human_wait_seconds += (now() - pending.since).total_seconds()
        run.replies.append((question, reply))
        step = run.steps[question.subtask_id]
        run.steps[step.subtask_id] = replace(step, status="running")
        run.status = "running"
        if reply.kind == "answer":
            self.send_message(reply.conversation_id, reply.sender_id, reply.text, reply.task_id)
        if pending.action:
            action = pending.action
            if reply.kind == "approve":
                run.approved[step.subtask_id] = action
            else:
                self._record(run, action, ToolResult(
                    action.task_id, action.action_id, "denied", {}, error="用户拒绝或取消了操作。",
                ))
        return self._update(reply.task_id, reply.sender_id)

    def get_run(self, task_id: str) -> TaskRun:
        run = self.runs[task_id]
        root = run.steps[run.root_id]
        return TaskRun(
            task_id, run.goal, run.status, run.assigned_at, run.final_output_at, run.ended_at,
            run.human_wait_seconds,
            tuple(message for message in self.messages
                  if message.task_id == task_id and message.conversation_id == run.group_id),
            tuple(run.steps.values()), tuple(run.operations), root.artifacts, root.summary, run.error,
            tuple(sorted({key for keys in run.recalls.values() for key in keys})),
            tuple(run.memory_updates), tuple(run.memory_errors),
        )
