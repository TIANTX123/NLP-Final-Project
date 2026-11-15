"""B 预设角色目录。与 demo 三角色对齐，便于联调；不修改公共 demo 代码。"""

from contracts import AgentSpec

AGENTS: tuple[AgentSpec, ...] = (
    AgentSpec("coordinator", "协调", ("委派",)),
    AgentSpec("researcher", "检索", ("搜索", "资料交接")),
    AgentSpec("writer", "写作与分析", ("报告", "脚本")),
)


def get_agent_specs() -> tuple[AgentSpec, ...]:
    """返回稳定的 AgentSpec 角色目录，供 AgentService.list_agents 使用。"""
    return AGENTS


def get_agent(agent_id: str) -> AgentSpec | None:
    for spec in AGENTS:
        if spec.agent_id == agent_id:
            return spec
    return None
