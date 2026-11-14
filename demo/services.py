"""C和D的模拟工具与记忆。所有数据保存在当前演示实例内。"""

from uuid import uuid4

from contracts import (
    AgentOutcome, ArtifactRef, MemoryEntry, MemoryUpdate, ToolRequest, ToolResult, ToolSpec,
)
from external_tools.service import ExternalTools
from local_tools.memory import MemoryService
from local_tools.workspace import CommandResult, LocalTools, WorkspaceAccess


CLEANER = """def clean(text):
    return "\\n".join(line.strip().lower() for line in text.splitlines() if line.strip()) + "\\n"
"""
SOURCES = {
    "windows.txt": "Alpha: Python 3.10\nBeta: Python 3.11\n",
    "linux.txt": "Alpha: Python 3.11\nBeta: Python 3.12\n",
}


def tool(name: str, description: str, *fields: str, approval: bool = False) -> ToolSpec:
    return ToolSpec(name, description, {
        "properties": {key: {"type": "string"} for key in fields},
        "required": list(fields),
    }, approval)


def succeeded(request: ToolRequest, *artifacts: ArtifactRef, **data) -> ToolResult:
    return ToolResult(request.task_id, request.action_id, "succeeded", data, artifacts)


def failed(request: ToolRequest, reason: str, **data) -> ToolResult:
    return ToolResult(request.task_id, request.action_id, "failed", data, error=reason)


class DemoWorkspace(WorkspaceAccess):
    def __init__(self, local: "DemoLocalTools", agent_id: str) -> None:
        self.local = local
        self.agent_id = agent_id
        self.paths: dict[tuple[str, str], str] = {}
        self.commits: set[str] = set()

    def read_artifact(self, artifact_id: str) -> bytes:
        ref, content = self.local.artifacts[artifact_id]
        if ref.owner_agent_id != self.agent_id:
            raise PermissionError("禁止读取其他Agent的私有产物。")
        return content

    def write_file(self, relative_path: str, content: bytes) -> ArtifactRef:
        if "/" in relative_path or "\\" in relative_path or ":" in relative_path:
            raise ValueError("演示工作空间只接受单个文件名。")
        suffix = relative_path.rpartition(".")[2]
        types = {"md": "text/markdown", "txt": "text/plain", "py": "text/x-python"}
        if suffix not in types:
            raise ValueError("支持.md、.txt文档及.py脚本。")
        ref = ArtifactRef(uuid4().hex, self.agent_id, relative_path, types[suffix])
        self.local.artifacts[ref.artifact_id] = (ref, content)
        return ref

    def store_file(self, task_id: str, name: str, content: bytes) -> ArtifactRef:
        ref = self.write_file(name, content)
        self.paths[task_id, name] = ref.artifact_id
        return ref

    def read_file(self, task_id: str, name: str) -> bytes:
        return self.read_artifact(self.paths[task_id, name])

    def run_command(self, argv: tuple[str, ...], timeout_seconds: float) -> CommandResult:
        # 固定命令映射到模拟响应，无宿主机进程执行。
        if argv == ("git", "commit"):
            commit = uuid4().hex[:12]
            self.commits.add(commit)
            return CommandResult(0, commit, "", False)
        if argv[:2] == ("git", "push") and len(argv) == 4 and argv[3] in self.commits:
            if argv[2] == "demo-unavailable":
                return CommandResult(1, "", "模拟远端不可用。", False)
            return CommandResult(0, argv[3], "", False)
        return CommandResult(1, "", "模拟工作空间拒绝该命令。", False)


class DemoLocalTools(LocalTools):
    def __init__(self) -> None:
        self.workspaces: dict[str, DemoWorkspace] = {}
        self.artifacts: dict[str, tuple[ArtifactRef, bytes]] = {}
        self.evidence: dict[str, set[str]] = {}

    def list_tools(self) -> tuple[ToolSpec, ...]:
        return (
            tool("create_file", "创建文件", "path", "text"),
            tool("read_file", "读取文件", "path"),
            tool("update_file", "修改已有文件", "path", "text"),
            tool("delete_file", "删除文件", "path"),
            tool("read_artifact", "读取产物", "artifact_id"),
            tool("share_artifact", "授权交接文件", "artifact_id", "receiver"),
            tool("inspect_input", "检查输入格式", "path"),
            tool("test_script", "模拟测试脚本", "script", "path"),
            tool("run_script", "模拟运行脚本", "script", "path"),
        )

    def workspace_for(self, agent_id: str) -> DemoWorkspace:
        if agent_id not in self.workspaces:
            self.workspaces[agent_id] = DemoWorkspace(self, agent_id)
        return self.workspaces[agent_id]

    def execute(self, request: ToolRequest) -> ToolResult:
        workspace = self.workspace_for(request.agent_id)
        task_id = request.task_id
        args = request.arguments
        name = request.tool_name
        try:
            if name in {"create_file", "update_file"}:
                path = args["path"]
                if ((task_id, path) in workspace.paths) != (name == "update_file"):
                    raise ValueError("创建要求文件不存在，修改要求文件已存在。")
                ref = workspace.store_file(task_id, path, args["text"].encode())
                return succeeded(request, ref)
            if name == "read_file":
                return succeeded(request, text=workspace.read_file(task_id, args["path"]).decode())
            if name == "delete_file":
                del workspace.paths[task_id, args["path"]]
                return succeeded(request)
            if name in {"read_artifact", "share_artifact"}:
                artifact_id = args["artifact_id"]
                content = workspace.read_artifact(artifact_id)
                if name == "read_artifact":
                    return succeeded(request, text=content.decode())
                original, _ = self.artifacts[artifact_id]
                receiver = self.workspace_for(args["receiver"])
                ref = receiver.store_file(task_id, original.name, content)
                return succeeded(request, ref)
            if name == "inspect_input":
                text = workspace.read_file(task_id, args["path"]).decode()
                return succeeded(request, has_blank_lines=any(not line.strip() for line in text.splitlines()))
            if name in {"test_script", "run_script"}:
                script = workspace.read_file(task_id, args["script"]).decode()
                text = workspace.read_file(task_id, args["path"]).decode()
                if script != CLEANER:
                    return failed(request, "测试失败：脚本未处理空行与大小写。", fix="inspect_format")
                # 用预设清洗规则产出可核查内容，与模拟脚本的预期行为一致。
                clean = lambda raw: "\n".join(line.strip().lower() for line in raw.splitlines() if line.strip()) + "\n"
                if name == "test_script":
                    assert clean(" A \n\nB\n") == "a\nb\n"
                    return succeeded(request, tests_passed=1)
                return succeeded(request, workspace.store_file(task_id, "cleaned.txt", clean(text).encode()))
            return failed(request, "未知本地工具。")
        except KeyError as error:
            return failed(request, f"文件或产物不存在：{error}")
        except PermissionError as error:
            return ToolResult(request.task_id, request.action_id, "denied", {}, error=str(error))
        except ValueError as error:
            return failed(request, str(error))

    def publish(self, task_id: str, artifacts: tuple[ArtifactRef, ...]) -> None:
        # 演示入口将已交付产物登记给评测和页面读取。
        self.evidence[task_id] = {ref.artifact_id for ref in artifacts}

    def read_evidence(self, task_id: str, artifact_id: str) -> bytes:
        if artifact_id not in self.evidence.get(task_id, set()):
            raise PermissionError("该产物未交付给此任务。")
        return self.artifacts[artifact_id][1]


class DemoExternalTools(ExternalTools):
    def __init__(self) -> None:
        self.pushes: list[ToolRequest] = []

    def list_tools(self) -> tuple[ToolSpec, ...]:
        return (
            tool("search", "查询固定来源", "platform"),
            tool("download", "下载固定资料", "source"),
            tool("git_commit", "模拟提交", "artifact_id"),
            tool("git_push", "模拟推送", "target", "commit_id", approval=True),
        )

    def execute(self, request: ToolRequest, workspace: WorkspaceAccess) -> ToolResult:
        args = request.arguments
        if request.tool_name == "search":
            platform = args["platform"]
            return succeeded(request, primary="unavailable", backup=f"{platform}.txt")
        if request.tool_name == "download":
            source = args["source"]
            if source not in SOURCES:
                return failed(request, "模拟主来源不可用。")
            return succeeded(request, workspace.write_file(source, SOURCES[source].encode()), source=source)
        if request.tool_name == "git_commit":
            workspace.read_artifact(args["artifact_id"])
            result = workspace.run_command(("git", "commit"), 5)
        elif request.tool_name == "git_push":
            self.pushes.append(request)
            result = workspace.run_command(("git", "push", args["target"], args["commit_id"]), 5)
        else:
            return failed(request, "未知外部工具。")
        if result.exit_code != 0:
            return failed(request, result.stderr)
        return succeeded(request, commit_id=result.stdout, simulated=True)


class DemoMemory(MemoryService):
    def __init__(self) -> None:
        self.entries: dict[str, MemoryEntry] = {}

    def recall(self, agent_id: str, goal: str) -> tuple[MemoryEntry, ...]:
        entry = self.entries.get(agent_id)
        return (entry,) if "清洗" in goal and entry else ()

    def learn(self, outcome: AgentOutcome) -> MemoryUpdate:
        learned = ()
        if outcome.agent_id not in self.entries and any(
            record.result.data.get("fix") == "inspect_format"
            for record in outcome.tool_records
        ):
            entry = MemoryEntry(uuid4().hex, outcome.agent_id, outcome.task_id, "先检查输入格式，再编写清洗脚本。")
            self.entries[outcome.agent_id] = entry
            learned = (entry.memory_id,)
        return MemoryUpdate(outcome.agent_id, outcome.task_id, learned,
                            "已保存格式检查经验。" if learned else "未产生新经验。")
