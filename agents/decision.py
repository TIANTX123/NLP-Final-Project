"""B的接口：角色配置和Agent决策。"""

from typing import Protocol

from contracts import AgentContext, AgentDecision, AgentSpec


class AgentService(Protocol):
    def list_agents(self) -> tuple[AgentSpec, ...]:
        """将角色目录agents返回给workflow/engine.py:Workflow.run_until_blocked(...)，
        供消息路由和决策使用。workflow/engine.py:Workflow.start_task(...)也用它校验协调Agent。
        """
        ...

    def decide(self, context: AgentContext) -> AgentDecision:
        """接收workflow/engine.py:Workflow.run_until_blocked(...)或workflow/engine.py:Workflow.advance_chat(...)发送的context。

        context包含任务信息、当前Agent和子任务、授权产物、可见会话和消息、协作对象、工具说明、
        委派进度、工具记录、用户请求与答复，以及local_tools/memory.py:MemoryService.recall(...)返回的memories。
        使用DeepSeek或HKGAI生成decision，将其返回给workflow/engine.py:Workflow.run_until_blocked(...)
        或workflow/engine.py:Workflow.advance_chat(...)。普通聊天只返回发消息动作。
        """
        ...
