"""面板展示口径：把 collect_metrics 的报告换算成面板第一行的程序核查汇总。

纯函数：不读文件、不调用模型、不落盘；传入 run 时只读取它的工具记录。
只改变展示，不改变 metrics.json 的任何字段。
"""

from evaluation.evidence import evidence

# 与 evidence.subtasks() 据以生成检查项的工具一致（run_script 只执行、不生成检查项，不在其中）。
CHECK_TOOLS = frozenset({"test_script", "test_browser", "html_readiness", "web_readiness"})


def attempted_checks(run):
    """返回跑过核查类工具的 (subtask_id, agent_id) 集合；run 为 None 时返回空集。

    复用 evidence(run, per_step=True)：与 subtasks() 取同一批经过筛选、去重的记录。
    """
    if run is None:
        return set()
    return {
        (record.request.subtask_id, record.request.agent_id)
        for record in evidence(run, per_step=True)
        if record.request.tool_name in CHECK_TOOLS
    }


def program_check_summary(report, run=None):
    """把 collect_metrics 返回的报告转成面板第一行的展示口径。

    返回 dict(value, passed, counted, unchecked, total)：
    - 没有委派子任务：value = "不适用"
    - 没有任何子任务有可适用的程序核查：value = "无程序核查"
    - 否则：value = "通过数/计入数（百分比）"，有未被核查的子任务时追加 "，另 N 项无程序核查"

    只有“checks 为空、status 为 unverified 且没跑过核查类工具”的子任务算无程序核查、
    不计入分母；执行失败（status 为 failed）以及跑过核查类工具但没有得出结论的子任务
    即使没有检查项也计入分母。不传 run 时无法区分“跑过核查但没出结论”与“从未跑过
    核查”，一律按无程序核查，行为与旧口径完全一致。
    只改变展示，不改变 metrics.json 的任何字段。
    """
    rows = report.get("subtask_checks") or ()
    total = len(rows)
    attempted = attempted_checks(run)
    unchecked = sum(
        1 for row in rows if row.get("status") == "unverified" and not row.get("checks")
        and (row.get("subtask_id"), row.get("agent_id")) not in attempted
    )
    counted = total - unchecked
    passed = sum(1 for row in rows if row.get("status") == "passed")
    if total == 0:
        value = "不适用"
    elif counted == 0:
        value = "无程序核查"
    else:
        value = f"{passed}/{counted}（{passed / counted:.0%}）"
        if unchecked:
            value += f"，另 {unchecked} 项无程序核查"
    return dict(value=value, passed=passed, counted=counted, unchecked=unchecked, total=total)
