"""验收条件自动生成：goal 进 → 判据出，零手写。

为任意已结束任务构造默认验收条件：task_completed 机械完成判定 +
quality_llm 展示型质量评审（LLM 独立评估），focus 按目标关键词自动归类
（与 Mid_Test 装载器共用同一分类）。页面的“质量评估”按需评审
（evaluation/quality.py）与后续整套运行入口都基于此；quality_llm 未配置
key 时 fail-closed，仅展示、不影响机械完成判定。
"""

from evaluation.mid_test import classify_focus
from evaluation.service import Criterion, EvaluationCase


def quality_criterion(case_id, goal, *, title=None):
    """LLM 质量评审的判据（仅展示）：focus 按目标关键词归类，title 缺省取 case_id。"""
    title = title or case_id
    return Criterion(f"{case_id}-quality", f"LLM 质量评估：{title}", "goal", "quality_llm",
                     {"title": title, "focus": classify_focus(goal)})


def auto_case(case_id, goal, *, title=None):
    """返回任务默认的 EvaluationCase：机械完成判定 + LLM 质量评审（仅展示）。"""
    return EvaluationCase(case_id, goal, (
        Criterion(f"{case_id}-done", "任务完成（机械判定）", "goal", "task_completed", True),
        quality_criterion(case_id, goal, title=title),
    ))
