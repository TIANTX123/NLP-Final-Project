"""D的接口：运行证据核验和批量指标。"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from contracts import HumanReply, HumanRequest, JSONValue, TaskRun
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
    ) -> EvaluationSummary:
        """接收课程用例cases、workflow/engine.py:create_workflow(...)返回的workflow、
        local_tools/workspace.py:LocalTools.read_evidence(...)读取函数和answer_request答复函数。

        将creator_id、kind、participants发送到workflow/engine.py:Workflow.open_conversation(...)，接收conversation。
        将conversation_id、user_id、goal、coordinator_id发送到workflow/engine.py:Workflow.start_task(...)，接收update。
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
