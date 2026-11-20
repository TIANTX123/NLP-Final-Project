"""A的流程接口：会话、委派、工具、用户确认和运行记录。"""

from typing import Literal, Protocol

from agents.decision import AgentService
from contracts import (
    Conversation, HumanReply, Message, Participant, TaskRun, TaskUpdate,
)
from external_tools.service import ExternalTools
from local_tools.memory import MemoryService
from local_tools.workspace import LocalTools


class Workflow(Protocol):
    def open_conversation(
        self,
        creator_id: str,
        kind: Literal["group", "direct"],
        participants: tuple[Participant, ...],
    ) -> Conversation:
        """接收main.py:run(...)或evaluation/service.py:Evaluator.run_suite(...)发送的creator_id、kind、participants。
        返回conversation给发起调用的函数。群聊包含用户和多个Agent，私聊限定为一个用户和一个Agent。
        """
        ...

    def send_message(
        self,
        conversation_id: str,
        sender_id: str,
        text: str,
        task_id: str | None = None,
    ) -> Message:
        """接收main.py:run(...)发送的conversation_id、sender_id、text、task_id（可选），返回message给main.py:run(...)。
        校验发送者及任务范围，按会话路由。可信入口绑定发送者身份。
        本文件的Workflow.run_until_blocked(...)使用同一套会话规则处理B返回的SendMessage。
        """
        ...

    def read_messages(self, conversation_id: str, viewer_id: str) -> tuple[Message, ...]:
        """接收main.py:run(...)发送的conversation_id、viewer_id，返回该成员可见的messages给main.py:run(...)。"""
        ...

    def advance_chat(self, conversation_id: str, user_id: str) -> tuple[Message, ...]:
        """接收main.py:run(...)发送的conversation_id、user_id。
        将可见消息等信息打包为context，发送到agents/decision.py:AgentService.decide(...)，接收decision。
        处理SendMessage或SendDirectMessage，将可见的新消息messages返回给main.py:run(...)。
        用户需要执行工具或委派时，通过workflow/engine.py:Workflow.start_task(...)建立任务。
        """
        ...

    def start_task(
        self, conversation_id: str, user_id: str, goal: str, coordinator_id: str
    ) -> TaskUpdate:
        """接收main.py:run(...)或evaluation/service.py:Evaluator.run_suite(...)发送的conversation_id、user_id、goal、coordinator_id。
        校验会话和成员，记录分配时间，建立根子任务，并将update返回给发起调用的函数。
        协调Agent须属于会话成员，并出现在agents/decision.py:AgentService.list_agents(...)返回的agents中。
        """
        ...

    def run_until_blocked(self, task_id: str, user_id: str) -> TaskUpdate:
        """接收main.py:run(...)或evaluation/service.py:Evaluator.run_suite(...)发送的task_id、user_id，返回update给发起调用的函数。

        1.分别调用agents/decision.py:AgentService.list_agents(...)、local_tools/workspace.py:LocalTools.list_tools(...)、
           external_tools/service.py:ExternalTools.list_tools(...)，接收agents、local_specs、external_specs。
        2.将agent_id、当前子任务goal发送到local_tools/memory.py:MemoryService.recall(...)，接收memories。
           将memories、已过滤的消息、委派进度、工具结果、授权产物、用户回复、可用工具、
           可见会话和协作对象组装为context，发送到agents/decision.py:AgentService.decide(...)，接收decision。
        3.处理发消息、委派协商、工具调用、澄清和结束。子任务按编号关联父任务，接手后等依赖完成再执行。
           将接手答复、调整意见和子任务结果随context送回agents/decision.py:AgentService.decide(...)供委派者处理。
           允许按原子任务编号提出修改版，拒绝循环依赖，根任务在依赖处理完毕后才能完成。
        4.将本地工具request发送到local_tools/workspace.py:LocalTools.execute(...)，接收result。
           外部工具先将request.agent_id发送到local_tools/workspace.py:LocalTools.workspace_for(...)，接收workspace，
           再将request、workspace发送到external_tools/service.py:ExternalTools.execute(...)，接收result。
           按task_id、action_id记录结果，通过context.tool_records交给agents/decision.py:AgentService.decide(...)。
           执行结果不确定时先核查外部状态。
        5.需要澄清或授权时，将问题绑定到发起Agent和子任务，仅暂停依赖该回复的工作。
           将pending_requests放入update，返回给main.py:run(...)或evaluation/service.py:Evaluator.run_suite(...)。
           根任务结束后，将每个参与Agent的outcome发送到local_tools/memory.py:MemoryService.learn(...)。
           将返回的memory_update写入TaskRun.memory_updates，再向调用方返回最终update。
           工具或Agent异常写入任务证据；学习异常单独记录，已交付的产物仍有效。
        """
        ...

    def submit_reply(self, reply: HumanReply) -> TaskUpdate:
        """接收main.py:run(...)或evaluation/service.py:Evaluator.run_suite(...)发送的reply，返回update给发起调用的函数。
        校验任务、会话、请求、答复人及答复类型，同一请求只消费一次。
        澄清时，由workflow/engine.py:Workflow.run_until_blocked(...)将原请求和reply放入context.human_replies，
        再发送到agents/decision.py:AgentService.decide(...)供原Agent处理。
        批准只开放绑定的那次工具调用，拒绝时保留产物并将结果交回原Agent。
        执行前复核保存的ToolSpec和原请求快照，参数变更时重新请求授权。
        """
        ...

    def get_run(self, task_id: str) -> TaskRun:
        """接收evaluation/service.py:Evaluator.run_suite(...)发送的task_id，返回run给该函数。
        run随后作为输入传入evaluation/service.py:Evaluator.evaluate_case(...)。
        """
        ...


def create_workflow(
    agents: AgentService,
    local_tools: LocalTools,
    memory: MemoryService,
    external_tools: ExternalTools,
) -> Workflow:
    """接收组装入口提供的agents、local_tools、memory、external_tools。
    返回workflow给组装入口，供main.py:run(...)或evaluation/service.py:Evaluator.run_suite(...)使用。
    流程实现和状态存储在这里组装。
    """
    from workflow.runtime import RuntimeWorkflow
    return RuntimeWorkflow(agents, local_tools, memory, external_tools)
