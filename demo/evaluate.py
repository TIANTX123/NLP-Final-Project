"""使用运行记录与交付产物核对演示预期。"""

from collections import defaultdict

from demo.scenarios import USER, open_group, publish_run
from evaluation.service import CaseResult, CheckResult, EvaluationSummary, Evaluator


class DemoEvaluator(Evaluator):
    def run_suite(self, cases, workflow, read_evidence, answer_request) -> EvaluationSummary:
        group = open_group(workflow)
        results = []
        for case in cases:
            update = workflow.start_task(group.conversation_id, USER, case.goal, "coordinator")
            for _ in range(10):
                update = workflow.run_until_blocked(update.task_id, USER)
                if not update.pending_requests:
                    break
                for question in update.pending_requests:
                    workflow.submit_reply(answer_request(question))
            run = publish_run(workflow, update.task_id)
            results.append(self.evaluate_case(case, run, read_evidence))
        return self.summarize(tuple(results))

    def evaluate_case(self, case, run, read_evidence) -> CaseResult:
        subtasks = defaultdict(list)
        checks = []
        for criterion in case.criteria:
            if criterion.rule == "tool_succeeded":
                matches = [
                    row for row in run.tool_records
                    if row.request.tool_name == criterion.expected
                ]
                passed = any(row.result.status == "succeeded" for row in matches)
                evidence = "、".join(row.result.status for row in matches) or "工具未执行"
            elif criterion.rule == "artifact_equals":
                expected = criterion.expected
                ref = next((ref for ref in run.artifacts if ref.name == expected["name"]), None)
                try:
                    passed = bool(ref and read_evidence(run.task_id, ref.artifact_id).decode() == expected["text"])
                    evidence = ("内容匹配" if passed else "内容错误") if ref else "产物缺失"
                except (OSError, ValueError, KeyError) as error:
                    passed, evidence = False, str(error)
            else:
                raise ValueError(f"未知演示判定规则：{criterion.rule}")
            result = CheckResult(criterion.criterion_id, passed, f"{criterion.description}：{evidence}")
            checks.append(result)
            if criterion.scope != "goal":
                subtasks[criterion.scope].append(passed)
        goal_passed = bool(checks) and run.status == "completed" and all(check.passed for check in checks)
        elapsed = (run.final_output_at - run.assigned_at).total_seconds() if run.final_output_at else None
        reason = None if goal_passed else run.error or "；".join(
            check.evidence for check in checks if not check.passed
        ) or "任务尚未完整结束。"
        return CaseResult(
            case.case_id, run.task_id, goal_passed, sum(all(items) for items in subtasks.values()),
            len(subtasks), elapsed, run.human_wait_seconds, tuple(checks), reason,
        )

    def summarize(self, results) -> EvaluationSummary:
        total = sum(result.subtasks_total for result in results)
        return EvaluationSummary(
            results,
            sum(result.goal_passed for result in results) / len(results) if results else None,
            sum(result.subtasks_passed for result in results) / total if total else None,
        )
