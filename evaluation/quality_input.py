"""质量评审输入装配的纯函数：token 估算、额度分配、产物去重、执行记录归并与按序装入。

只整理文本，不读文件、不调用模型；读取产物与排定优先级由 evaluation/service.py 完成。
"""

import json
import math
from typing import NamedTuple

# DeepSeek 官方给出的换算比例：1 个英文字符约 0.3 token，1 个中文字符约 0.6 token。
ASCII_TOKENS_PER_CHAR = 0.3
OTHER_TOKENS_PER_CHAR = 0.6

# 执行记录分组时，"目标"依次取这些参数里第一个有值的；都取不到则只按成员和工具分组。
TARGET_KEYS = ("app_id", "test_file", "path", "script", "artifact_id", "query")
TARGET_CHARS = 64
DATA_CHARS = 300
SEPARATOR_TOKENS = 1   # 小节之间的空行（两个换行）估算占 1 个 token，各段记账时一并计入
# 浏览器类工具的返回带 browser 报告；test_browser 不带用例时只是打开页面观察，不构成功能验证。
BROWSER_TOOLS = ("test_browser", "web_readiness", "html_readiness")
BROWSER_STATES = {"passed": "页面检查通过", "failed": "页面检查失败", "unverified": "页面检查未验证"}
KIND_LABELS = (("observe", "只读观察"), ("succeeded", "成功"), ("failed", "失败"), ("denied", "被拒"), ("unknown", "结果未知"))

TOOL_HEADER = "执行记录（同一成员、工具、目标只列最后一次实际执行的结果，其余各次以计数注明；被拒表示未执行，只读观察不构成功能验证）："
TOOL_OMITTED = "（另有 {count} 组更早的执行记录因长度上限未展示）"
FILE_CLIPPED = "（该文件共 {total} 字符，因长度上限仅展示前 {shown} 字符（约 {percent}%）；未展示部分不能认定通过）"
FILE_OMITTED = "（该文件共 {total} 字符，因长度上限未展示）"
COPY_NOTE = "（{copy} 与 {name} 内容相同，不重复展示）"
HISTORY_OMITTED = "（另有 {count} 条更早的消息因长度上限未展示）"
HISTORY_CUT = "（该消息因长度上限截断）"


class ArtifactText(NamedTuple):
    """读取后的产物：text 为 None 表示不可读，原因在 error。"""

    name: str
    text: str | None
    error: str | None = None


def estimate_tokens(text):
    """按字符类别估算 token 数，向上取整。"""
    ascii_chars = len(text.encode("ascii", errors="ignore"))
    return math.ceil(ascii_chars * ASCII_TOKENS_PER_CHAR + (len(text) - ascii_chars) * OTHER_TOKENS_PER_CHAR)


def allocate(sizes, budget):
    """各文件可展示的量：总量放得下则全量；否则在放不下的文件间均分额度，小文件用剩的额度让给大文件。"""
    sizes, budget = list(sizes), max(int(budget), 0)
    shown, left = [0] * len(sizes), list(sizes)
    pending = [index for index, size in enumerate(sizes) if size > 0]
    while pending and budget > 0:
        share = budget // len(pending)
        if share == 0:
            break
        small = [index for index in pending if left[index] <= share]
        if not small:
            for index in pending:
                shown[index] += share
            break
        for index in small:
            shown[index] += left[index]
            budget -= left[index]
            left[index] = 0
        pending = [index for index in pending if left[index] > 0]
    return shown


def fit_chars(text, max_tokens):
    """不超过 max_tokens 的最长前缀长度。"""
    if estimate_tokens(text) <= max_tokens:
        return len(text)
    low, high = 0, len(text)  # low 可展示，high 超额
    while high - low > 1:
        middle = (low + high) // 2
        if estimate_tokens(text[:middle]) <= max_tokens:
            low = middle
        else:
            high = middle
    return low


def fit(lines, budget, overhead=0):
    """按顺序装入整行，每行另计 overhead 的附加开销，返回 (装下的行, 未能装入的行数)。"""
    kept, used = [], 0
    for index, line in enumerate(lines):
        need = estimate_tokens(line) + overhead
        if used + need > budget:
            return kept, len(lines) - index
        kept.append(line)
        used += need
    return kept, 0


def dedupe(files):
    """内容相同的文件只保留第一次出现的，返回 (文件, 同内容副本名称列表)；不可读的产物不参与去重。"""
    unique, first = [], {}
    for file in files:
        if file.text is not None and file.text in first:
            first[file.text][1].append(file.name)
        else:
            entry = [file, []]
            if file.text is not None:
                first[file.text] = entry
            unique.append(entry)
    return [(file, copies) for file, copies in unique]


def artifact_sections(files, budget):
    """产物小节：副本只提一次；放不下时在放不下的文件间均分额度并写明比例，额度耗尽后的文件写明未展示。"""
    entries = dedupe(files)
    # 每个小节连同它前面的分隔空行记账：标题、副本说明、不可读与空文件的固定小节先扣除。
    heads, notes, sizes = [], [[] for _ in entries], []
    for (file, copies), own in zip(entries, notes):
        own.extend(COPY_NOTE.format(copy=copy, name=file.name) for copy in copies)
        if file.text is None:
            heads.append(f"### {file.name}\n（产物不可读：{_cut(file.error or '未知原因')}）")
            sizes.append(0)
        elif not file.text:
            heads.append(f"### {file.name}\n（空文件）")
            sizes.append(0)
        else:
            heads.append(f"### {file.name}\n")
            sizes.append(estimate_tokens(file.text))
    budget -= sum(estimate_tokens(head) + SEPARATOR_TOKENS for head in heads)
    budget -= sum(estimate_tokens(note) + SEPARATOR_TOKENS for own in notes for note in own)
    # 未全文展示的文件要附一句说明，说明连同它前面的换行也占额度：按位数最多的写法预留，
    # 再反复分配到"未全文展示的文件"不再增加为止（每继续一轮至少多一个文件，必然结束）。
    notice = estimate_tokens("\n" + FILE_CLIPPED.format(total=10 ** 12, shown=10 ** 12, percent=100))
    clipped = []
    for _ in range(len(entries) + 1):
        shares = allocate(sizes, budget - notice * len(clipped))
        grown = [index for index, (size, share) in enumerate(zip(sizes, shares)) if share < size]
        if len(grown) <= len(clipped):
            break
        clipped = grown
    sections = []
    for index, ((file, _), share) in enumerate(zip(entries, shares)):
        if not sizes[index]:
            section = heads[index]
        elif share == 0:
            section = f"{heads[index]}{FILE_OMITTED.format(total=len(file.text))}"
        else:
            shown = fit_chars(file.text, share)
            section = f"{heads[index]}{file.text[:shown]}"
            if shown < len(file.text):
                section += "\n" + FILE_CLIPPED.format(total=len(file.text), shown=shown, percent=round(100 * shown / len(file.text)))
        sections.append(section)
        sections.extend(notes[index])
    return sections


def tool_sections(records, budget):
    """执行记录：从最新一组往前装（最新的不被省略），展示时按时间先后；装不下的写明组数。"""
    if not records:
        return ["执行记录：无"]
    lines = [f"- {line}" for line in reversed(execution_records(records))]
    # 标题、分隔空行与省略说明本身也占额度，先留出来。
    budget -= estimate_tokens(TOOL_HEADER) + 2 * SEPARATOR_TOKENS + estimate_tokens(TOOL_OMITTED.format(count=len(records)))
    kept, dropped = fit(lines, max(budget, 0), SEPARATOR_TOKENS)
    sections = [TOOL_HEADER, *reversed(kept)]
    if dropped:
        sections.append(TOOL_OMITTED.format(count=dropped))
    return sections


def history_sections(messages, user_id, budget):
    """群聊：最近的在前，每条完整送；只有最新一条单独放不下时才截断并注明，其余装不下的写明条数。

    用户消息已在"用户输入"给出，不重复。
    """
    recent = [message for message in reversed(messages) if message.sender_id != user_id]
    if not recent:
        return ["群聊：无成员消息"]
    sections, used = [], 0
    for index, message in enumerate(recent):
        rest = len(recent) - index - 1
        # 省略说明连同它前面的分隔空行也占额度，先留出来。
        reserve = estimate_tokens(HISTORY_OMITTED.format(count=rest + 1)) + SEPARATOR_TOKENS if rest else 0
        line = f"{message.sender_id}: {message.text or ''}"
        need = estimate_tokens(line) + SEPARATOR_TOKENS
        if used + need + reserve <= budget:
            sections.append(line)
            used += need
            continue
        # 整条放不下：只有最新一条值得截断保留，其余直接省略。
        room = budget - used - estimate_tokens(HISTORY_CUT) - SEPARATOR_TOKENS - reserve
        shown = fit_chars(line, max(room, 0)) if not sections else 0
        if shown:
            sections.append(line[:shown] + HISTORY_CUT)
        if rest + (not shown):
            sections.append(HISTORY_OMITTED.format(count=rest + (not shown)))
        break
    return sections


def execution_records(records):
    """工具记录按 成员 × 工具 × 目标 归并，每组一行，按该组最后一次调用的时间先后排列。"""
    groups = {}
    for position, record in enumerate(records):
        key = (record.request.agent_id, record.request.tool_name, _target(record.request.arguments))
        groups.setdefault(key, []).append((position, record))
    ordered = sorted(groups, key=lambda key: groups[key][-1][0])
    return [_describe(key, [record for _, record in groups[key]]) for key in ordered]


def _target(arguments):
    for key in TARGET_KEYS:
        value = arguments.get(key)
        if value:
            text = str(value)
            return text if len(text) <= TARGET_CHARS else "…" + text[1 - TARGET_CHARS:]   # 保留末尾的文件名
    return ""


def _cases(value):
    """用例参数可能是 JSON 字符串，也可能是列表；解析不了按未声明处理。"""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, list) else None


def _cut(text):
    """超过上限的文本截到 DATA_CHARS，并以省略号标明后面还有内容。"""
    return text[:DATA_CHARS - 1] + "…" if len(text) > DATA_CHARS else text


def _kind(record):
    """一次调用的归类：只读观察 / 成功 / 失败 / 被拒（未执行）/ 结果未知。"""
    status, tool = record.result.status, record.request.tool_name
    if status in {"denied", "failed"}:
        return status
    if status == "succeeded" and tool == "test_browser":
        report = (record.result.data or {}).get("browser")
        reported = report.get("cases") if isinstance(report, dict) else None
        if not _cases(record.request.arguments.get("cases", [])) and not (isinstance(reported, list) and reported):
            return "observe"
    return status if status in {"succeeded", "unknown"} else "unknown"


def _summary(record):
    """结果摘要：测试类工具给出计数，其余工具给出返回数据开头。"""
    data, tool = record.result.data or {}, record.request.tool_name
    if tool == "test_script" and type(data.get("tests_run")) is int:
        passed = data.get("tests_passed")
        text = f"{passed}/{data['tests_run']} 项测试通过" if type(passed) is int else f"共 {data['tests_run']} 项测试"
        extra = "，".join(f"{label} {data[key]}" for key, label in (("tests_failed", "失败"), ("tests_errors", "错误"), ("tests_skipped", "跳过")) if data.get(key))
        return text + (f"（{extra}）" if extra else "")
    report = data.get("browser")
    if tool in BROWSER_TOOLS and isinstance(report, dict):
        state = BROWSER_STATES.get(report.get("status"), f"状态 {report.get('status')}")
        cases = [case for case in report.get("cases") or [] if isinstance(case, dict)] if isinstance(report.get("cases"), list) else []
        declared = _cases(record.request.arguments.get("cases", []))
        details = []
        if cases:
            details.append(f"{len(cases)} 个用例，其中 {sum(1 for case in cases if case.get('assertions', 0))} 个带断言")
        elif declared:
            details.append(f"声明 {len(declared)} 个用例，未报告用例结果")
        errors = sum(len(report.get(key)) for key in ("page_errors", "request_errors") if isinstance(report.get(key), list))
        if errors:
            details.append(f"页面或请求错误 {errors} 处")
        return state + ("，" + "，".join(details) if details else "")
    return _cut(str(data)) or "无返回数据"


def _reason(record):
    return _cut(record.result.error or _summary(record))


def _counts(records):
    if not records:
        return ""
    kinds = [_kind(record) for record in records]
    parts = [f"{label}×{kinds.count(kind)}" for kind, label in KIND_LABELS if kinds.count(kind)]
    return f"{len(records)} 次：" + "、".join(parts)


def _describe(key, records):
    agent, tool, target = key
    label = f"{agent} × {tool}" + (f" × {target}" if target else "")
    executed = [index for index, record in enumerate(records) if record.result.status != "denied"]
    if not executed:
        return f"{label}：全部 {len(records)} 次被拒（未执行）：{_reason(records[-1])}"
    last = executed[-1]
    kind, record = _kind(records[last]), records[last]
    if kind == "observe":
        line = f"{label}：仅只读观察（无断言）：{_summary(record)}"
    elif kind == "succeeded":
        line = f"{label}：成功：{_summary(record)}"
    elif kind == "failed":
        line = f"{label}：失败：{_reason(record)}"
    else:
        line = f"{label}：结果未知：{_reason(record)}"
    before, after = _counts(records[:last]), _counts(records[last + 1:])
    return line + (f"（此前 {before}）" if before else "") + (f"（之后 {after}）" if after else "")
