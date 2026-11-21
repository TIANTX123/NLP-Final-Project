"""D的接口：运行证据核验和批量指标。"""

from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from contracts import HumanReply, HumanRequest, JSONValue, Participant, TaskRun
from workflow.engine import Workflow


@dataclass(frozen=True)
class Criterion:
    # evaluation/service.py:Evaluator.evaluate_case(...)从case.criteria读取判定规则和预期值。
    criterion_id: str
    description: str
    scope: str  # "goal" 为总体目标，其他值为测试集中的子任务标识。
    rule: str
    expected: JSONValue


@dataclass(frozen=True)
class EvaluationCase:
    # evaluation/service.py:Evaluator.run_suite(...)将goal发送到workflow/engine.py:Workflow.start_task(...)，将case交给evaluation/service.py:Evaluator.evaluate_case(...)。
    case_id: str
    goal: str
    criteria: tuple[Criterion, ...]


@dataclass(frozen=True)
class CheckResult:
    # evaluation/service.py:Evaluator.evaluate_case(...)按Criterion生成判定与实际证据，并写入CaseResult.checks。
    criterion_id: str
    passed: bool
    evidence: str


@dataclass(frozen=True)
class CaseResult:
    # evaluation/service.py:Evaluator.evaluate_case(...)将result返回给evaluation/service.py:Evaluator.run_suite(...)，供evaluation/service.py:Evaluator.summarize(...)汇总。子任务数量来自测试标准。
    case_id: str
    task_id: str
    goal_passed: bool
    subtasks_passed: int
    subtasks_total: int
    elapsed_seconds: float | None
    human_wait_seconds: float
    checks: tuple[CheckResult, ...]
    failure_reason: str | None


@dataclass(frozen=True)
class EvaluationSummary:
    # evaluation/service.py:Evaluator.summarize(...)将summary返回给evaluation/service.py:Evaluator.run_suite(...)。分母为空时对应完成率为None。
    cases: tuple[CaseResult, ...]
    goal_completion_rate: float | None
    subtask_completion_rate: float | None


# C的local_tools/workspace.py · read_evidence(task_id, artifact_id)。
ReadEvidence = Callable[[str, str], bytes]


class Evaluator(Protocol):
    def run_suite(
        self,
        cases: tuple[EvaluationCase, ...],
        workflow: Workflow,
        read_evidence: ReadEvidence,
        answer_request: Callable[[HumanRequest], HumanReply],
        *,
        rosters: Mapping[str, tuple[str, ...]] | None = None,
    ) -> EvaluationSummary:
        """接收课程用例cases、workflow/engine.py:create_workflow(...)返回的workflow、
        local_tools/workspace.py:LocalTools.read_evidence(...)读取函数和answer_request答复函数。
        可选rosters以case_id为键给出该用例所属群的agent名单；缺项按回退链取名单：
        workflow.agents.list_agents(...)，再回退旧三角色。名单相同的相邻用例复用同一群聊。

        将creator_id、kind、participants发送到workflow/engine.py:Workflow.open_conversation(...)，接收conversation。
        将conversation_id、user_id、goal、coordinator_id（名单第一个agent）发送到workflow/engine.py:Workflow.start_task(...)，接收update。
        将task_id、user_id发送到workflow/engine.py:Workflow.run_until_blocked(...)，接收update。
        将待答的HumanRequest传给answer_request，接收reply并发送到workflow/engine.py:Workflow.submit_reply(...)，接收update。
        任务结束后，将task_id发送到workflow/engine.py:Workflow.get_run(...)，接收run。
        将case、run、read_evidence发送到evaluation/service.py:Evaluator.evaluate_case(...)，接收result。
        将所有results发送到evaluation/service.py:Evaluator.summarize(...)，接收summary并返回给评测入口。
        预期值和评测规则留在本模块。
        """
        ...

    def evaluate_case(
        self, case: EvaluationCase, run: TaskRun, read_evidence: ReadEvidence
    ) -> CaseResult:
        """接收evaluation/service.py:Evaluator.run_suite(...)发送的case、run、read_evidence。
        run来自workflow/engine.py:Workflow.get_run(...)。将task_id、artifact_id通过read_evidence
        发送到local_tools/workspace.py:LocalTools.read_evidence(...)，接收证据content。
        按评测规则检查产物、工具结果和会话证据。耗时采用assigned_at到final_output_at，缺少最终输出时记录失败原因。
        将result返回给evaluation/service.py:Evaluator.run_suite(...)，供evaluation/service.py:Evaluator.summarize(...)汇总。
        """
        ...

    def summarize(self, results: tuple[CaseResult, ...]) -> EvaluationSummary:
        """接收evaluation/service.py:Evaluator.run_suite(...)发送的results。
        将汇总结果summary返回给evaluation/service.py:Evaluator.run_suite(...)，供性能报告使用。
        """
        ...


# ---------------------------------------------------------------------------
# D 的真实实现：判定规则与预期值留在本模块，课程发布的封闭测试集零改动可跑。
#
# 口径与 demo/evaluate.py 的 DemoEvaluator 对齐：
#   goal_passed = 有检查项 且 run.status=="completed" 且 全部检查通过
#   elapsed_seconds = final_output_at - assigned_at（缺最终输出时为 None）
#   human_wait_seconds 原样透传（由工作流在 submit_reply 时累计）
#   完成率分母为 0 时对应值为 None
#
# 名单回退链：run_suite 的 rosters 显式参数 → workflow.agents.list_agents()
# → 旧三角色兜底（保封闭测试集零改动可跑）；协调者取名单第一个 agent。
# 同群续作：名单相同的相邻用例复用同一群聊，名单变化即开新群。
# 单例失败隔离：子任务总数按 case.criteria 保留、全部计为未完成（不丢分母）。
# ---------------------------------------------------------------------------

# 兜底参与者约定，对齐 demo/scenarios.py；运行时以 rosters/workflow 名单优先。
USER_ID = "user"
COORDINATOR_ID = "coordinator"
AGENT_IDS = ("coordinator", "researcher", "writer")
MAX_ADVANCE_ROUNDS = 20


def _find_artifact(run: TaskRun, name):
    return next((ref for ref in run.artifacts if ref.name == name), None)


def _subtask_total(case: EvaluationCase) -> int:
    # 测试标准中的子任务维度：scope != "goal" 的检查项按 scope 分组计数。
    return len({criterion.scope for criterion in case.criteria if criterion.scope != "goal"})


def _expected_fields(expected: JSONValue):
    if isinstance(expected, dict):
        return expected.get("name"), expected.get("text")
    return expected, None


class RealEvaluator:
    """规则评测实现：驱动 workflow 跑完每条用例，再按 criteria 核验证据。"""

    def run_suite(
        self,
        cases: tuple[EvaluationCase, ...],
        workflow: Workflow,
        read_evidence: ReadEvidence,
        answer_request: Callable[[HumanRequest], HumanReply],
        *,
        rosters: Mapping[str, tuple[str, ...]] | None = None,
    ) -> EvaluationSummary:
        # 按名单变化分组：名单相同的相邻用例（同场景 Task1→Task2）复用同一群聊，
        # 名单变化即开新群。rosters 键为 case_id；缺项走名单回退链。
        results = []
        conversation_id = None
        current_roster = ()
        for case in cases:
            roster = self._roster_for(case.case_id, rosters, workflow)
            if roster != current_roster:
                conversation_id = workflow.open_conversation(
                    USER_ID, "group",
                    (Participant(USER_ID, "human"), *(Participant(agent_id, "agent") for agent_id in roster)),
                ).conversation_id
                current_roster = roster
            try:
                results.append(
                    self._run_case(
                        case, workflow, conversation_id, roster[0], read_evidence, answer_request,
                    )
                )
            except (KeyError, OSError, PermissionError, ValueError) as error:
                # 单条用例失败不拖垮整个套件；子任务总数按测试标准保留，全部计为未完成。
                results.append(CaseResult(
                    case.case_id, "", False, 0, _subtask_total(case), None, 0.0, (), str(error),
                ))
        return self.summarize(tuple(results))

    @staticmethod
    def _roster_for(case_id: str, rosters, workflow: Workflow) -> tuple[str, ...]:
        roster = rosters.get(case_id) if rosters else None
        if roster:
            return tuple(roster)
        agents = getattr(workflow, "agents", None)
        list_agents = getattr(agents, "list_agents", None)
        if callable(list_agents):
            # 兼容 AgentSpec 目录与直接的 id 序列。
            roster = tuple(getattr(spec, "agent_id", spec) for spec in list_agents())
            if roster:
                return roster
        return AGENT_IDS

    def _run_case(
        self, case: EvaluationCase, workflow: Workflow, conversation_id: str,
        coordinator_id: str, read_evidence: ReadEvidence,
        answer_request: Callable[[HumanRequest], HumanReply],
    ) -> CaseResult:
        update = workflow.start_task(conversation_id, USER_ID, case.goal, coordinator_id)
        for _ in range(MAX_ADVANCE_ROUNDS):
            update = workflow.run_until_blocked(update.task_id, USER_ID)
            if not update.pending_requests:
                break
            for question in update.pending_requests:
                workflow.submit_reply(answer_request(question))
        run = workflow.get_run(update.task_id)
        return self.evaluate_case(case, run, read_evidence)

    def evaluate_case(
        self, case: EvaluationCase, run: TaskRun, read_evidence: ReadEvidence
    ) -> CaseResult:
        subtasks = defaultdict(list)
        checks = []
        for criterion in case.criteria:
            passed, evidence = self._check(criterion, run, read_evidence)
            checks.append(
                CheckResult(criterion.criterion_id, passed, f"{criterion.description}：{evidence}")
            )
            if criterion.scope != "goal":
                subtasks[criterion.scope].append(passed)
        goal_passed = bool(checks) and run.status == "completed" and all(check.passed for check in checks)
        elapsed = (run.final_output_at - run.assigned_at).total_seconds() if run.final_output_at else None
        reason = None
        if not goal_passed:
            reason = run.error or "；".join(
                check.evidence for check in checks if not check.passed
            ) or "任务尚未完整结束。"
        return CaseResult(
            case.case_id, run.task_id, goal_passed,
            sum(all(items) for items in subtasks.values()), len(subtasks),
            elapsed, run.human_wait_seconds, tuple(checks), reason,
        )

    def summarize(self, results: tuple[CaseResult, ...]) -> EvaluationSummary:
        total = sum(result.subtasks_total for result in results)
        return EvaluationSummary(
            tuple(results),
            sum(result.goal_passed for result in results) / len(results) if results else None,
            sum(result.subtasks_passed for result in results) / total if total else None,
        )

    def _check(self, criterion: Criterion, run: TaskRun, read_evidence: ReadEvidence) -> tuple[bool, str]:
        rule = criterion.rule
        expected = criterion.expected
        if rule == "tool_succeeded":
            statuses = [
                record.result.status for record in run.tool_records
                if record.request.tool_name == expected
            ]
            return any(status == "succeeded" for status in statuses), "、".join(statuses) or "工具未执行"
        if rule in ("artifact_equals", "artifact_contains", "artifact_exists"):
            name, text = _expected_fields(expected)
            ref = _find_artifact(run, name)
            if rule == "artifact_exists":
                return ref is not None, "产物存在" if ref else "产物缺失"
            if not name:
                return False, "预期值需包含 name"
            ref = _find_artifact(run, name)
            if ref is None:
                return False, "产物缺失"
            try:
                content = read_evidence(run.task_id, ref.artifact_id).decode("utf-8")
            except (KeyError, OSError, PermissionError, UnicodeDecodeError, ValueError) as error:
                return False, f"产物不可读：{error}"
            if text is None:
                return False, "预期值需包含 text"
            if rule == "artifact_equals":
                return content == text, "内容匹配" if content == text else "内容错误"
            return text in content, "内容包含预期文本" if text in content else "内容不含预期文本"
        raise ValueError(f"未知判定规则：{rule}")
