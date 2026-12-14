"""面板展示口径：把 collect_metrics 的报告换算成面板第一行的程序核查汇总。

纯函数：不读文件、不调用模型、不落盘。只改变展示，不改变 metrics.json 的任何字段。
"""


def program_check_summary(report):
    """把 collect_metrics 返回的报告转成面板第一行的展示口径。

    返回 dict(value, passed, counted, unchecked, total)：
    - 没有委派子任务：value = "不适用"
    - 没有任何子任务有可适用的程序核查：value = "无程序核查"
    - 否则：value = "通过数/计入数（百分比）"，有未被核查的子任务时追加 "，另 N 项无程序核查"

    只有“checks 为空且 status 为 unverified”的子任务算无程序核查、不计入分母；
    执行失败（status 为 failed）的子任务即使没有检查项也计入分母。
    只改变展示，不改变 metrics.json 的任何字段。
    """
    rows = report.get("subtask_checks") or ()
    total = len(rows)
    unchecked = sum(
        1 for row in rows if row.get("status") == "unverified" and not row.get("checks")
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
