"""B 角色目录：可写入的角色包 + 兼容默认三角色。

组装层先 configure_agents / load_pack 写入名单，再 create_workflow。
A 的 Workflow 只调用 list_agents() / decide()（见 Interfaces.md）。
任务文本 goal 仍由 A 的 start_task(..., goal=...) 传入，不放在 B 配置口。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from contracts import AgentSpec


@dataclass(frozen=True)
class RoleConfig:
    """单个 Agent 的定义（含决策用提示词）。"""

    agent_id: str
    role: str
    prompt: str
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True)
class ScenarioPack:
    """当前生效的一组角色；可由 from_roles / configure 动态创建。"""

    scenario_id: str
    title: str
    roles: tuple[RoleConfig, ...]
    coordinator_id: str

    def specs(self) -> tuple[AgentSpec, ...]:
        return tuple(
            AgentSpec(item.agent_id, item.role, item.capabilities) for item in self.roles
        )

    def get(self, agent_id: str) -> RoleConfig | None:
        for item in self.roles:
            if item.agent_id == agent_id:
                return item
        return None

    def prompt_for(self, agent_id: str) -> str:
        role = self.get(agent_id)
        if role is None:
            return "你是多智能体系统中的一名协作 Agent。"
        return role.prompt

    @classmethod
    def from_roles(
        cls,
        roles: Sequence[RoleConfig],
        *,
        coordinator_id: str,
        scenario_id: str = "custom",
        title: str = "custom",
    ) -> ScenarioPack:
        if not roles:
            raise ValueError("roles 不能为空")
        ids = [item.agent_id for item in roles]
        if len(ids) != len(set(ids)):
            raise ValueError("agent_id 必须唯一")
        for item in roles:
            if not item.agent_id.strip():
                raise ValueError("agent_id 不能为空")
            if not item.prompt.strip():
                raise ValueError(f"agent_id={item.agent_id!r} 的 prompt 不能为空")
        if coordinator_id not in ids:
            raise ValueError(f"coordinator_id={coordinator_id!r} 不在角色名单中")
        return cls(
            scenario_id=scenario_id,
            title=title,
            roles=tuple(roles),
            coordinator_id=coordinator_id,
        )


# 兼容默认：与原先 demo 三角色对齐，不是考试现成包。
DEFAULT_PACK = ScenarioPack.from_roles(
    (
        RoleConfig(
            "coordinator",
            "协调",
            "你是协调者：拆解目标、协商角色、委派与汇总；可依据子任务结果 finish。",
            ("委派",),
        ),
        RoleConfig(
            "researcher",
            "检索",
            (
                "你是检索者：搜索、下载、澄清范围、资料交接；需要写作或脚本时可委派 writer。"
                "范围不清时可用 send_direct_message 私聊用户确认。"
            ),
            ("搜索", "资料交接"),
        ),
        RoleConfig(
            "writer",
            "写作与分析",
            "你是写作者/分析者：写 md/txt、脚本测试运行；缺资料时可委派 researcher。",
            ("报告", "脚本"),
        ),
    ),
    coordinator_id="coordinator",
    scenario_id="demo",
    title="demo",
)

AGENTS: tuple[AgentSpec, ...] = DEFAULT_PACK.specs()


def get_agent_specs() -> tuple[AgentSpec, ...]:
    """返回兼容默认三角色（旧测试）。运行时以 DeepSeekAgentService 当前 pack 为准。"""
    return DEFAULT_PACK.specs()


def get_agent(agent_id: str) -> AgentSpec | None:
    role = DEFAULT_PACK.get(agent_id)
    if role is None:
        return None
    return AgentSpec(role.agent_id, role.role, role.capabilities)
