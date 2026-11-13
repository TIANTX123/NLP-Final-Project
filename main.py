from pathlib import Path

from agents.demo import ToolRequest
from evaluation.demo import evaluate_demo
from workflow.review_task import resume_review_task, run_review_task


PROJECT_DIR = Path(__file__).resolve().parent
STATUS_LABELS = {
    "completed": "完成（已模拟推送）",
    "rejected": "部分完成（用户拒绝推送）",
    "cancelled": "部分完成（确认已取消）",
    "failed": "失败",
}


def read_approval(action: ToolRequest) -> bool | None:
    print(f"等待确认：是否模拟将 {action.input_path.name} 推送到演示仓库？")
    while True:
        try:
            answer = input("请输入「批准」或「拒绝」：").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n确认已取消。")
            return None

        if answer == "批准":
            return True
        if answer == "拒绝":
            return False
        print("回复无效，任务仍在等待确认。")


def main() -> int:
    print("影评统计 · 协作骨架演示")
    try:
        goal = input("请输入任务：").strip()
    except (EOFError, KeyboardInterrupt):
        print("\n没有收到任务。")
        return 2

    if not goal:
        print("请输入一条任务后再运行。")
        return 2

    run = run_review_task(
        goal,
        sample_path=PROJECT_DIR / "samples" / "reviews.txt",
        runs_dir=PROJECT_DIR / "runs",
    )
    print(f"任务编号：{run.task_id}")
    print(f"分工：协调 Agent → 分析 Agent（{run.assigned_agent}）")
    if run.report_path is not None:
        print(f"报告：{run.report_path}")

    if run.pending_action is not None:
        answer = read_approval(run.pending_action)
        resume_review_task(run, approved=answer)

    evaluation = evaluate_demo(run)
    print(f"任务状态：{STATUS_LABELS[run.status]}")
    print(f"报告检查：{evaluation.message}")
    if run.push_receipt is not None:
        print(f"模拟推送记录：{run.push_receipt}")
    if run.error is not None:
        print(f"失败原因：{run.error}")
    print(f"总耗时（含等待确认）：{run.elapsed_seconds:.3f} 秒")

    if run.status == "failed" or not evaluation.passed:
        return 1
    return 0 if run.status == "completed" else 3


if __name__ == "__main__":
    raise SystemExit(main())
