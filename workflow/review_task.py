from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from typing import Literal
from uuid import uuid4

from agents.demo import ToolRequest, analysis_decision, coordinator_decision, push_decision
from external_tools.git import simulate_push
from local_tools.reviews import write_review_report


TaskStatus = Literal["awaiting_approval", "completed", "rejected", "cancelled", "failed"]
ANALYSIS_SCRIPT = Path(__file__).resolve().parents[1] / "local_tools" / "reviews.py"


@dataclass
class TaskRun:
    task_id: str
    goal: str
    assigned_agent: str
    started_at: datetime
    _started_timer: float
    status: TaskStatus = "awaiting_approval"
    finished_at: datetime | None = None
    elapsed_seconds: float = 0.0
    report_path: Path | None = None
    pending_action: ToolRequest | None = None
    push_receipt: Path | None = None
    error: str | None = None

    def finish(self, status: TaskStatus) -> None:
        """结束任务并记录总耗时。"""
        self.status = status
        self.finished_at = datetime.now(timezone.utc)
        self.elapsed_seconds = perf_counter() - self._started_timer


def run_review_task(goal: str, sample_path: Path, runs_dir: Path) -> TaskRun:
    """执行报告步骤，保存下一项需要用户确认的操作。"""
    started_timer = perf_counter()
    started_at = datetime.now(timezone.utc)
    assignment = coordinator_decision(goal)
    run = TaskRun(uuid4().hex, assignment.goal, assignment.agent, started_at, started_timer)

    try:
        request = analysis_decision(assignment, sample_path)
        if request.name != "review_report":
            raise ValueError(f"无法执行工具 {request.name}。")
        run.report_path = write_review_report(
            request.input_path, runs_dir / run.task_id / "report.md"
        )
        run.pending_action = push_decision(ANALYSIS_SCRIPT)
    except FileNotFoundError as exc:
        run.error = f"找不到文件或目录：{exc.filename}"
        run.finish("failed")
    except (OSError, ValueError) as exc:
        run.error = str(exc)
        run.finish("failed")

    return run


def resume_review_task(run: TaskRun, approved: bool | None) -> None:
    """根据用户回复继续同一任务。拒绝和取消都保留已生成的报告。"""
    action = run.pending_action
    report_path = run.report_path
    if run.status != "awaiting_approval" or action is None or report_path is None:
        raise ValueError("这项任务没有等待确认的操作。")
    if approved is not True and approved is not False and approved is not None:
        raise ValueError("需要明确的批准、拒绝或取消。")

    run.pending_action = None
    if approved is None:
        run.finish("cancelled")
        return
    if approved is False:
        run.finish("rejected")
        return

    try:
        if action.name != "simulate_push":
            raise ValueError(f"无法执行工具 {action.name}。")
        run.push_receipt = simulate_push(
            action.input_path, report_path.with_name("simulated_push.txt")
        )
    except (OSError, ValueError) as exc:
        run.error = str(exc)
        run.finish("failed")
        return

    run.finish("completed")
