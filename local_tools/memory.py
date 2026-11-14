"""C的接口：每个Agent独立存取和更新经验。"""

from typing import Protocol

from contracts import AgentOutcome, MemoryEntry, MemoryUpdate


class MemoryService(Protocol):
    def recall(self, agent_id: str, goal: str) -> tuple[MemoryEntry, ...]:
        """接收workflow/engine.py:Workflow.run_until_blocked(...)发送的agent_id、goal。
        将memories返回给该函数。该函数把memories放入context发送到agents/decision.py:AgentService.decide(...)。
        """
        ...

    def learn(self, outcome: AgentOutcome) -> MemoryUpdate:
        """接收workflow/engine.py:Workflow.run_until_blocked(...)在任务结束时发送的outcome。
        outcome包含任务和Agent编号、目标、可见子任务与工具记录、任务状态、摘要、错误及曾取回的经验编号。
        将memory_update返回给workflow/engine.py:Workflow.run_until_blocked(...)并写入TaskRun.memory_updates，
        供evaluation/service.py:Evaluator.evaluate_case(...)评测。
        """
        ...
