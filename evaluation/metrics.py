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
    from evaluation.evidence import subtasks, browser_evidence
    binding=getattr(runtime.workflow,'application_tasks',{}).get(task_id,{})
    application_bound=bool(binding.get('application_id'))
    planned = getattr(runtime.workflow, 'acceptance', {}).get(task_id, ())
    cache={}
    def read_artifact(ref):
        # Read canonical immutable bytes, never execute files or refresh apps.
        if ref.artifact_id not in cache:
            with runtime.services.local_tools._storage.transaction() as db:
                stored,content,origin=runtime.services.local_tools._storage.artifact(db,ref.artifact_id)
            if stored!=ref or origin not in (None,task_id):raise PermissionError('产物来源不属于本任务。')
            cache[ref.artifact_id]=content
        return cache[ref.artifact_id]
    formal=getattr(runtime.workflow,'applications',{}).get(binding.get('application_id'))
    rows=subtasks(run,application_bound=application_bound,criteria=planned,read_artifact=read_artifact,formal_application=formal)
    passed=sum(row['status']=='passed' for row in rows)
    _,web,web_failed,browser_cases,mapped=browser_evidence(run)
    checks = []
    planned = getattr(runtime.workflow, 'acceptance', {}).get(task_id, ())
    for index, item in enumerate(planned):
        criterion = Criterion(str(index), item['description'], 'goal', item['rule'], item.get('expected'))
        # Keep old human verdicts on disk for compatibility, but do not count
        # them as automatic evidence. No reviewer/model is invoked here.
        if criterion.rule in {'manual','human_confirmed'} and str(index) in mapped and not web_failed:
            checks.append(dict(description=criterion.description,status='passed',evidence='对应编号的浏览器用例已实际执行并通过断言；不推断未覆盖行为。'))
            continue
        if criterion.rule in {'manual','human_confirmed'}:
            checks.append(dict(description=criterion.description, status='unverified', evidence='未取得能验证该条件的程序证据，自动记为未验证；不要求人工确认。'))
            continue
        if criterion.rule not in {'artifact_exists','artifact_equals','artifact_contains','tool_succeeded','task_completed'}:
            checks.append(dict(description=criterion.description,status='unverified',evidence='当前自动统计仅执行本地规则，不调用模型评审。'))
            continue
        try:
            case = EvaluationCase(task_id, run.goal, (criterion,))
            result = runtime.evaluator.evaluate_case(case, run, runtime.services.local_tools.read_evidence)
            check = result.checks[0]
            checks.append(dict(description=criterion.description, status='passed' if check.passed else 'failed', evidence=check.evidence))
        except (OSError, ValueError, KeyError, TypeError) as error:
            checks.append(dict(description=criterion.description, status='unverified', evidence=str(error)))
    for record in web:
        report=record.result.data.get('browser',{})
        if report.get('status') in {'failed','unverified'}:
            checks.append(dict(description='实际网页检查',status='failed' if report['status']=='failed' else 'unverified',
                               evidence=report.get('reason') or str(report.get('page_errors') or report.get('syntax') or report.get('cases'))[:1400]))
    status = ('failed'  if run.status in {'failed', 'partial', 'cancelled'} or any(c['status']=='failed' for c in checks)
              else 'passed' if checks and all(c['status']=='passed' for c in checks) else 'unverified')
    elapsed = (run.final_output_at - run.assigned_at).total_seconds() if run.final_output_at else None
    duration = (run.ended_at - run.assigned_at).total_seconds() if run.ended_at else None
    return dict(task_id=task_id, status=run.status, goal_status=status,
                subtasks_passed=passed, subtasks_total=len(steps),subtask_checks=rows,
                subtasks_executed=sum(step.status=='completed' for step in steps),
                subtasks_unverified=sum(row['status']=='unverified' for row in rows),
                subtask_completion_rate=passed/len(steps) if steps else None,
                elapsed_seconds=elapsed, observed_seconds=duration,
                human_wait_seconds=run.human_wait_seconds, checks=checks,
                assessment_method='local_rules',
                subtask_basis='Actual delegated subtasks excluding root; only local-rule checks count; historical human flags never count. Unverified steps stay in the denominator.')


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
