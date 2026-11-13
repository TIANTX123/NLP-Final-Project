from dataclasses import dataclass

from workflow.review_task import TaskRun


EXPECTED_COUNTS = (
    "- 正面：2 条",
    "- 负面：1 条",
    "- 合计：3 条",
)


@dataclass(frozen=True)
class Evaluation:
    passed: bool
    message: str


def evaluate_demo(run: TaskRun) -> Evaluation:
    """打开首轮样例的实际报告，核对约定好的三个数字。"""
    if run.report_path is None:
        return Evaluation(False, "任务失败。没有生成报告。")

    try:
        lines = run.report_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        return Evaluation(False, f"无法读取报告。{exc}")

    counts = tuple(line for line in lines if line.startswith("- "))
    if counts != EXPECTED_COUNTS:
        return Evaluation(False, "报告数字与样例预期不符，应为正面 2、负面 1、合计 3。")

    return Evaluation(True, "报告通过检查，正面 2 条、负面 1 条、合计 3 条。")
