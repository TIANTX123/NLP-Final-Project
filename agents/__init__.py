"""Agent 的任务分工和工具选择。

组装层先写入角色，再交给 A 的 workflow（Interfaces 仅 list_agents / decide）：
任务 goal 仍由 start_task(..., goal=...) 传入，不经过 B 配置口。

    from agents import DeepSeekAgentService, RoleConfig
    agents = DeepSeekAgentService()
    agents.configure_agents(
        [RoleConfig("lead", "Lead", "You are ..."), ...],
        coordinator_id="lead",
    )
    # workflow = create_workflow(agents, local, memory, external)
    # participants = human + agents.list_agents()
    # start_task(..., goal=任务文本, coordinator_id=agents.get_pack().coordinator_id)
"""

from agents.outcome_summary import compose_task_outcome_summary
from agents.roles import DEFAULT_PACK, RoleConfig, ScenarioPack
from agents.service import DeepSeekAgentService, create_agent_service

__all__ = [
    "DEFAULT_PACK",
    "DeepSeekAgentService",
    "RoleConfig",
    "ScenarioPack",
    "compose_task_outcome_summary",
    "create_agent_service",
]
