"""固定的演示场景。流程只接收标准AgentDecision和ToolRequest。"""

from agents.decision import AgentService
from contracts import (
    AgentContext, AgentSpec, AskHuman, CallTool, Delegate, Finish, Participant,
    RespondToDelegation, SendDirectMessage, SendMessage,
)
from demo.services import CLEANER, DemoExternalTools, DemoLocalTools, DemoMemory
from demo.workflow import DemoWorkflow
from evaluation.service import Criterion, EvaluationCase


USER = "user"
AGENTS = (
    AgentSpec("coordinator", "协调", ("委派",)),
    AgentSpec("researcher", "检索", ("搜索", "资料交接")),
    AgentSpec("writer", "写作与分析", ("报告", "脚本")),
)
COMPARE = "比较两个项目的安装要求，生成Markdown摘要"
CLEAN = "清洗文本，测试脚本并申请推送"
FOLLOW_UP = "清洗另一份文本，测试脚本并申请推送"
SCENARIOS = (COMPARE, CLEAN, FOLLOW_UP)


def make_case(goal: str, platform: str = "windows") -> EvaluationCase:
    if goal == COMPARE:
        return EvaluationCase("comparison", goal, (
            Criterion("sources", "成功获取备选来源", "search", "tool_succeeded", "download"),
            Criterion("report", "摘要符合确认范围", "report", "artifact_equals", {
                "name": "comparison.md",
                "text": "# 安装要求对比\n\n" + {
                    "windows": "Alpha: Python 3.10\nBeta: Python 3.11\n",
                    "linux": "Alpha: Python 3.11\nBeta: Python 3.12\n",
                }[platform],
            }),
        ))
    expected = "beta\ngamma\n" if goal == FOLLOW_UP else "alpha\nbeta\n"
    return EvaluationCase("cleanup", goal, (
        Criterion("tests", "脚本测试通过", "testing", "tool_succeeded", "test_script"),
        Criterion("output", "清洗结果正确", "output", "artifact_equals", {
            "name": "cleaned.txt", "text": expected,
        }),
        Criterion("push", "模拟推送成功", "goal", "tool_succeeded", "git_push"),
    ))


class DemoAgents(AgentService):
    def __init__(self, push_failure: bool = False) -> None:
        self.push_failure = push_failure
        self.contexts: list[AgentContext] = []

    def list_agents(self) -> tuple[AgentSpec, ...]:
        return AGENTS

    def decide(self, context: AgentContext):
        # 固定决策按输入的状态选择动作；A的Workflow不需要认识演示场景。
        self.contexts.append(context)
        step = context.active_subtask
        chat = next(chat for chat in context.conversations if chat.kind == "group") if any(
            chat.kind == "group" for chat in context.conversations
        ) else context.conversations[0]
        if step is None:
            return SendMessage(chat.conversation_id, f"{context.agent_id}已收到。")

        records = {
            record.request.tool_name: record.result
            for record in context.tool_records if record.request.subtask_id == step.subtask_id
        }
        children = tuple(item for item in context.subtasks if item.parent_subtask_id == step.subtask_id)
        artifacts = tuple(
            artifact for result in records.values() for artifact in result.artifacts
            if artifact.owner_agent_id == step.assignee_id
        )
        if step.status == "proposed":
            if step.goal == "撰写安装摘要":
                return RespondToDelegation(step.subtask_id, "request_changes", "请允许我先委派检索。")
            return RespondToDelegation(step.subtask_id, "accept", "接手任务。")
        if step.parent_subtask_id is None:
            if not children:
                return Delegate("writer", "撰写安装摘要" if context.goal == COMPARE else "清洗并验证文本")
            child = children[0]
            if child.status == "changes_requested":
                return Delegate("writer", "检索后撰写安装摘要", revises_subtask_id=child.subtask_id)
            outcome = child.status if child.status in {"completed", "partial", "failed"} else "failed"
            return Finish(outcome, child.summary or "子任务未交付。", child.artifacts)
        if step.goal == "核验独立工作空间":
            return self._check_workspace(records)
        if step.assignee_id == "researcher":
            return self._research(context, chat, records)
        if context.goal == COMPARE:
            if not children:
                return Delegate("researcher", "检索指定系统上的安装要求")
            if children[0].status != "completed":
                return Finish("failed", "无法取得安装要求。")
            if "read_artifact" not in records:
                shared = children[0].artifacts[0]
                return CallTool("read_artifact", {"artifact_id": shared.artifact_id})
            if "create_file" not in records:
                if records["read_artifact"].status != "succeeded":
                    return Finish("failed", "无法读取交接资料。")
                return CallTool("create_file", {
                    "path": "comparison.md", "text": "# 安装要求对比\n\n" + records["read_artifact"].data["text"],
                })
            return Finish("completed", "已生成安装要求摘要。", records["create_file"].artifacts)
        return self._cleanup(context, records, artifacts, children)

    def _research(self, context, group, records):
        human = next(member.participant_id for member in group.participants if member.kind == "human")
        direct = next((chat for chat in context.conversations if chat.kind == "direct"), None)
        if direct is None:
            return SendDirectMessage(human, "我会在这里确认报告范围。")
        replies = [reply for question, reply in context.human_replies
                   if question.subtask_id == context.active_subtask.subtask_id]
        if not replies:
            return AskHuman(direct.conversation_id, human, "比较哪个系统的安装要求？请输入 Windows 或 Linux。")
        reply = replies[-1]
        if reply.kind == "cancel":
            return Finish("failed", "用户取消了范围确认。")
        platform = (reply.text or "").strip().lower()
        if platform not in {"windows", "linux"}:
            return AskHuman(direct.conversation_id, human, "请选择 Windows 或 Linux。")
        if "search" not in records:
            return CallTool("search", {"platform": platform})
        downloads = [
            record.result for record in context.tool_records
            if record.request.tool_name == "download"
            and record.request.subtask_id == context.active_subtask.subtask_id
        ]
        if not downloads:
            return CallTool("download", {"source": records["search"].data["primary"]})
        if len(downloads) == 1 and downloads[0].status == "failed":
            return CallTool("download", {"source": records["search"].data["backup"]})
        if downloads[-1].status != "succeeded":
            return Finish("failed", "主来源和备选来源均不可用。")
        if "share_artifact" not in records:
            return CallTool("share_artifact", {
                "artifact_id": downloads[-1].artifacts[0].artifact_id, "receiver": "writer",
            })
        shared = records["share_artifact"]
        return Finish("completed", "资料已交接。", shared.artifacts) if shared.status == "succeeded" else Finish(
            "failed", "资料交接失败。",
        )

    def _check_workspace(self, records):
        calls = (
            ("create_file", {"path": "input.txt", "text": "检索Agent的文件"}),
            ("read_file", {"path": "input.txt"}),
            ("update_file", {"path": "input.txt", "text": "已修改"}),
            ("delete_file", {"path": "input.txt"}),
        )
        for name, arguments in calls:
            if name not in records:
                return CallTool(name, arguments)
            result = records[name]
            if result.status != "succeeded":
                return Finish("failed", result.error or "文件操作失败。")
            if name == "read_file" and result.data.get("text") != "检索Agent的文件":
                return Finish("failed", "同名文件的内容发生串用。")
        return Finish("completed", "独立空间内完成同名文件的增删改查。")

    def _cleanup(self, context, records, artifacts, children):
        follow_up = context.goal == FOLLOW_UP
        path = "input.txt"
        script = "clean.py"
        args = {"script": script, "path": path}
        if "create_file" not in records:
            return CallTool("create_file", {"path": path, "text": " BETA \n\n GAMMA\n" if follow_up else " ALPHA \n\n BETA\n"})
        if not children:
            return Delegate("researcher", "核验独立工作空间")
        if children[0].status != "completed":
            return Finish("failed", "工作空间核验失败。")
        if context.memories and "inspect_input" not in records:
            return CallTool("inspect_input", {"path": path})
        if not any(artifact.name == script for artifact in artifacts):
            return CallTool("create_file", {"path": script, "text": CLEANER if context.memories else "def clean(text): return text"})
        test = records.get("test_script")
        if test is None or (test.status == "failed" and "update_file" in records):
            return CallTool("test_script", args)
        if test.status == "failed":
            if "inspect_input" not in records:
                return CallTool("inspect_input", {"path": path})
            return CallTool("update_file", {"path": script, "text": CLEANER})
        if "run_script" not in records:
            return CallTool("run_script", args)
        if records["run_script"].status != "succeeded":
            return Finish("failed", "清洗运行失败。")
        if "git_commit" not in records:
            script_ref = next(artifact for artifact in reversed(artifacts) if artifact.name == script)
            return CallTool("git_commit", {"artifact_id": script_ref.artifact_id})
        if records["git_commit"].status != "succeeded":
            return Finish("partial", "清洗成功，模拟提交失败。", records["run_script"].artifacts)
        if "git_push" not in records:
            return CallTool("git_push", {
                "target": "demo-unavailable" if self.push_failure else "demo-main",
                "commit_id": records["git_commit"].data["commit_id"],
            })
        output = (*records["run_script"].artifacts,
                  next(artifact for artifact in reversed(artifacts) if artifact.name == script))
        pushed = records["git_push"]
        if pushed.status == "succeeded":
            return Finish("completed", "清洗与测试通过，已模拟推送。", output)
        return Finish("partial", f"清洗成功。推送结果：{pushed.error}", output)


def build_demo(push_failure: bool = False) -> DemoWorkflow:
    # 采用现有create_workflow的依赖形状，使用演示实现作为独立组装入口。
    return DemoWorkflow(DemoAgents(push_failure), DemoLocalTools(), DemoMemory(), DemoExternalTools())


def open_group(workflow: DemoWorkflow):
    return workflow.open_conversation(
        USER, "group", (Participant(USER, "human"), *(Participant(agent.agent_id, "agent") for agent in AGENTS)),
    )


def publish_run(workflow: DemoWorkflow, task_id: str):
    run = workflow.get_run(task_id)
    workflow.local.publish(task_id, run.artifacts)
    return run
