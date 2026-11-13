from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Assignment:
    agent: str
    goal: str


@dataclass(frozen=True)
class ToolRequest:
    name: str
    input_path: Path


def coordinator_decision(goal: str) -> Assignment:
    """将首轮演示目标交给分析 Agent。"""
    return Assignment(agent="analysis", goal=goal)


def analysis_decision(assignment: Assignment, sample_path: Path) -> ToolRequest:
    """接收委派，在首轮演示中请求影评统计工具。"""
    if assignment.agent != "analysis":
        raise ValueError(f"分析 Agent 收到了发给 {assignment.agent} 的任务。")
    return ToolRequest(name="review_report", input_path=sample_path)


def push_decision(script_path: Path) -> ToolRequest:
    """报告生成后，提出需要用户确认的模拟推送。"""
    return ToolRequest(name="simulate_push", input_path=script_path)
