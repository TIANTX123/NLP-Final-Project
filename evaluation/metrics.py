"""Automatic, evidence-based metrics. No extra model call, no tool re-execution."""
from dataclasses import asdict
import json
import os
from pathlib import Path
from uuid import uuid4

from evaluation.service import Criterion, EvaluationCase


def collect_metrics(runtime, task_id):
    """Receive the authenticated TaskRun; return counters plus explicit acceptance evidence."""
    run = runtime.workflow.get_run(task_id)
    steps = [step for step in run.subtasks if step.parent_subtask_id is not None]
    passed = sum(step.status == 'completed' for step in steps)
    checks = []
    planned = getattr(runtime.workflow, 'acceptance', {}).get(task_id, ())
    for index, item in enumerate(planned):
        criterion = Criterion(str(index), item['description'], 'goal', item['rule'], item.get('expected'))
        if criterion.rule == 'human_confirmed':
            checks.append(dict(description=criterion.description, status='passed' if criterion.expected is True else 'failed', evidence='用户在验收界面明确记录的检查结果。'))
            continue
        if criterion.rule == 'manual':
            checks.append(dict(description=criterion.description, status='unverified', evidence='需要实际功能验收；不能从完成声明推断通过。'))
            continue
        try:
            case = EvaluationCase(task_id, run.goal, (criterion,))
            result = runtime.evaluator.evaluate_case(case, run, runtime.services.local_tools.read_evidence)
            check = result.checks[0]
            checks.append(dict(description=criterion.description, status='passed' if check.passed else 'failed', evidence=check.evidence))
        except (OSError, ValueError, KeyError, TypeError) as error:
            checks.append(dict(description=criterion.description, status='unverified', evidence=str(error)))
    status = ('failed' if run.status in {'failed', 'partial', 'cancelled'} or any(c['status']=='failed' for c in checks)
              else 'passed' if checks and all(c['status']=='passed' for c in checks) else 'unverified')
    elapsed = (run.final_output_at - run.assigned_at).total_seconds() if run.final_output_at else None
    duration = (run.ended_at - run.assigned_at).total_seconds() if run.ended_at else None
    return dict(task_id=task_id, status=run.status, goal_status=status,
                subtasks_passed=passed, subtasks_total=len(steps),
                subtask_completion_rate=passed/len(steps) if steps else None,
                elapsed_seconds=elapsed, observed_seconds=duration,
                human_wait_seconds=run.human_wait_seconds, checks=checks,
                subtask_basis='Actual delegated subtasks, excluding root; completed status is execution evidence, not independent quality certification.')


def save_metrics(runtime, task_id):
    """Persist per-task metrics and same-conversation totals, including failed/unknown cases."""
    report = collect_metrics(runtime, task_id)
    directory = runtime.root / 'tasks' / task_id
    directory.mkdir(parents=True, exist_ok=True)
    _write(directory / 'metrics.json', report)
    current = runtime.workflow.runs[task_id]
    cases = [collect_metrics(runtime, key) for key, run in runtime.workflow.runs.items()
             if run.group_id == current.group_id and run.status in {'completed','failed','partial','cancelled'}]
    total = sum(c['subtasks_total'] for c in cases)
    summary = dict(cases=cases, tasks_total=len(cases), tasks_passed=sum(c['goal_status']=='passed' for c in cases),
                   tasks_unverified=sum(c['goal_status']=='unverified' for c in cases),
                   goal_completion_rate=sum(c['goal_status']=='passed' for c in cases)/len(cases) if cases else None,
                   subtask_completion_rate=sum(c['subtasks_passed'] for c in cases)/total if total else None)
    _write(runtime.root / 'metrics.json', summary)
    return report, summary


def _write(path, value):
    temporary = path.with_name('.metrics-' + uuid4().hex)
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
