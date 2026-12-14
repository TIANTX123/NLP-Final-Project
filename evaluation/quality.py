"""按需 LLM 质量评审记录：评审结果只写入 tasks/<task_id>/quality.json。

评审结果不进入 metrics.json，不影响程序核查与总体目标判定；评审只在页面
显式点击时运行一次。记录为三态：passed（通过）/ failed（未通过）/
unavailable（评估未完成：评审器抛出任何异常时降级落盘，不向外抛）。
"""

import json
from datetime import datetime, timezone

from evaluation.auto_criteria import quality_criterion
from evaluation.metrics import _write
from evaluation.service import QUALITY_UNAVAILABLE_PREFIX, EvaluationCase

# 状态 → 面板文字与颜色：只含固定词表，不含评审证据。
QUALITY_LABELS = {"passed": "通过", "failed": "未通过", "unavailable": "评估未完成"}
QUALITY_COLORS = {"passed": "#1f8f4e", "failed": "#c43c3c", "unavailable": "#b7791f"}


def evaluate_quality(runtime, task_id):
    """运行一次 LLM 质量评审，写入 tasks/<task_id>/quality.json 并返回记录。

    复用 quality_llm 规则的输入装配与注入评审器。evaluate_case 抛出任何异常时
    降级为 unavailable（不向外抛）；写盘失败（OSError）向外抛。
    """
    run = runtime.workflow.get_run(task_id)
    criterion = quality_criterion(task_id, run.goal)
    try:
        case = EvaluationCase(task_id, run.goal, (criterion,))
        check = runtime.evaluator.evaluate_case(
            case, run, runtime.services.local_tools.read_evidence,
        ).checks[0]
    except Exception as error:  # noqa: BLE001 — 评审器是外部依赖，任何失败都降级为未完成
        status = "unavailable"
        evidence = f"{QUALITY_UNAVAILABLE_PREFIX}{error}"
    else:
        # 证据带“描述：”前缀，去掉后即纯评审证据。
        prefix = f"{criterion.description}："
        evidence = check.evidence
        if evidence.startswith(prefix):
            evidence = evidence[len(prefix):]
        if check.passed:
            status = "passed"
        elif evidence.startswith(QUALITY_UNAVAILABLE_PREFIX):
            status = "unavailable"
        else:
            status = "failed"
    record = dict(
        task_id=task_id, status=status, evidence=evidence,
        assessed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    directory = runtime.root / "tasks" / task_id
    directory.mkdir(parents=True, exist_ok=True)
    _write(directory / "quality.json", record)
    return record


def load_quality(runtime, task_id):
    """读取已落盘的评审记录；没有记录、不可读或内容不符时返回 None。"""
    path = runtime.root / "tasks" / task_id / "quality.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    if record.get("task_id") != task_id or record.get("status") not in QUALITY_LABELS:
        return None
    if not isinstance(record.get("evidence"), str):
        return None
    return record


def quality_status_html(record):
    """状态文字的 HTML 片段；只含固定词表和颜色，不含评审证据。"""
    status = record["status"]
    return f'<span style="color:{QUALITY_COLORS[status]}">{QUALITY_LABELS[status]}</span>'
