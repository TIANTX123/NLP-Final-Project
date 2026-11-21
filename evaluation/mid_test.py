"""Mid_Test 场景装载器：把课程发布的多场景 md 定义转为评测用例与名单。

输入目录结构（课程中期测试集；默认路径见 AGENTS.md 红线 8 的记载）：
    <directory>/scenario_*/01_role_initialization.md   # 群成员与角色提示
    <directory>/scenario_*/0N_task_N.md                # 每个任务贴到群里的目标

产出：`(cases, rosters)`
    cases   —— tuple[EvaluationCase, ...]；每条任务一个用例，判定标准 =
               机械规则 task_completed（完成判定）+ 质量规则 quality_llm
               （LLM 独立评估，仅展示），scope 均为 "goal"，不占子任务分母。
    rosters —— {case_id: 名单}；配合 run_suite(..., rosters=rosters) 实现
               同场景 Task1→Task2 同群续作、不同场景各开新群。

机制通用化：不绑定具体场景数量、命名与角色名单，凡符合同构目录即可装载。
"""

from pathlib import Path
import re

from evaluation.service import Criterion, EvaluationCase

DEFAULT_MID_TEST_DIR = Path(r"D:\git\myProjects\NLP\Final Project\Mid_Test")

ROLE_INIT_NAME = "01_role_initialization.md"

# 质量评估的验收提示类型：按任务目标关键词归类，未命中时归入 general。
# 四个具名类型对应 NewTask 的四类验收点（预约功能 / 新闻事实来源 /
# 投资依据风险 / HTML 幻灯片内容与翻页）。
FOCUS_KEYWORDS = (
    ("software", ("booking", "dashboard", "预约", "看板", "房间")),
    ("news", ("news", "fact-check", "fact check", "新闻")),
    ("slides", ("slides", "slide", "幻灯片", "presentation")),
    ("investment", ("investment", "portfolio", "semiconductor", "投资")),
)


def _parse_roles(text: str) -> tuple[str, ...]:
    # 「Agent ID | Role」表按行序提取 `agent_id`；第一个即协调者。
    ids = []
    for line in text.splitlines():
        match = re.match(r"^\|\s*`([^`]+)`\s*\|", line.strip())
        if match:
            agent_id = match.group(1).strip()
            if agent_id and agent_id not in ids:
                ids.append(agent_id)
    if not ids:
        raise ValueError("角色初始化文件缺少 Agent ID 表。")
    return tuple(ids)


def _parse_goal(text: str) -> str:
    # 任务目标取 ```text 围栏块；缺失视为格式错误。
    match = re.search(r"```text\s*\n(.*?)```", text, re.DOTALL)
    if match is None:
        raise ValueError("任务文件缺少 ```text 围栏块。")
    return match.group(1).strip()


def _parse_title(text: str) -> str:
    for line in text.splitlines():
        if line.startswith("#"):
            return line.lstrip("#").strip()
    return ""


def _classify_focus(goal: str) -> str:
    lowered = goal.lower()
    for focus, keywords in FOCUS_KEYWORDS:
        if any(keyword in lowered for keyword in keywords):
            return focus
    return "general"


def _scenario_dirs(directory: Path) -> list[Path]:
    if not directory.is_dir():
        raise ValueError(f"Mid_Test 目录不存在：{directory}")
    found = [
        entry for entry in sorted(directory.iterdir(), key=lambda item: item.name)
        if entry.is_dir() and (entry / ROLE_INIT_NAME).is_file()
    ]
    if not found:
        raise ValueError(f"目录中未发现场景子目录：{directory}")
    return found


def load_mid_test(directory=DEFAULT_MID_TEST_DIR):
    """读取场景目录，返回 (cases, rosters)。目录可传参覆盖默认课程测试集路径。"""
    directory = Path(directory)
    cases = []
    rosters = {}
    for scenario in _scenario_dirs(directory):
        roles = _parse_roles((scenario / ROLE_INIT_NAME).read_text(encoding="utf-8"))
        scenario_id = re.sub(r"\s+", "_", scenario.name.strip())
        task_paths = sorted(path for path in scenario.glob("0*_task_*.md") if path.is_file())
        if not task_paths:
            raise ValueError(f"场景缺少任务文件：{scenario.name}")
        for order, path in enumerate(task_paths, start=1):
            text = path.read_text(encoding="utf-8")
            goal = _parse_goal(text)
            title = _parse_title(text)
            case_id = f"{scenario_id}-task{order}"
            criteria = (
                Criterion(f"{case_id}-done", "任务完成（机械判定）", "goal", "task_completed", True),
                Criterion(
                    f"{case_id}-quality",
                    f"LLM 质量评估：{title or path.stem}",
                    "goal", "quality_llm",
                    {"title": title, "focus": _classify_focus(goal)},
                ),
            )
            cases.append(EvaluationCase(case_id, goal, criteria))
            rosters[case_id] = roles
    return tuple(cases), rosters
