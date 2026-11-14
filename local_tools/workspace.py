"""C的接口：本地工具、私有沙箱、文件交接和证据读取。"""

from dataclasses import dataclass
from typing import Protocol

from contracts import ArtifactRef, ToolRequest, ToolResult, ToolSpec


@dataclass(frozen=True)
class CommandResult:
    # local_tools/workspace.py:WorkspaceAccess.run_command(...)将command_result返回给external_tools/service.py:ExternalTools.execute(...)。
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool


class WorkspaceAccess(Protocol):
    """绑定单个Agent的访问能力。相对路径和命令都受对应沙箱约束。"""

    def read_artifact(self, artifact_id: str) -> bytes:
        """接收external_tools/service.py:ExternalTools.execute(...)发送的artifact_id。
        将已授权文件的content返回给external_tools/service.py:ExternalTools.execute(...)。
        """
        ...

    def write_file(self, relative_path: str, content: bytes) -> ArtifactRef:
        """接收external_tools/service.py:ExternalTools.execute(...)发送的relative_path、content。
        保存到绑定的工作空间，将artifact返回给external_tools/service.py:ExternalTools.execute(...)并写入ToolResult.artifacts。
        """
        ...

    def run_command(self, argv: tuple[str, ...], timeout_seconds: float) -> CommandResult:
        """接收external_tools/service.py:ExternalTools.execute(...)发送的argv、timeout_seconds。
        在绑定的沙箱中执行允许的命令，将command_result返回给external_tools/service.py:ExternalTools.execute(...)。
        """
        ...


class LocalTools(Protocol):
    def list_tools(self) -> tuple[ToolSpec, ...]:
        """将local_specs返回给workflow/engine.py:Workflow.run_until_blocked(...)。
        覆盖文件增删改查、代码写入与测试运行、受控文件交接。文档读写限于.md和.txt，代码工具可读写脚本。
        """
        ...

    def execute(self, request: ToolRequest) -> ToolResult:
        """接收workflow/engine.py:Workflow.run_until_blocked(...)发送的request。
        按request.agent_id选择沙箱，校验tool_name、arguments和产物权限。文件交接按授权在接收方沙箱生成副本。
        将result返回给workflow/engine.py:Workflow.run_until_blocked(...)，带回task_id、action_id、状态、数据、产物或失败原因。
        """
        ...

    def workspace_for(self, agent_id: str) -> WorkspaceAccess:
        """接收workflow/engine.py:Workflow.run_until_blocked(...)发送的agent_id。
        将绑定该Agent的workspace返回给该函数，随request发送到external_tools/service.py:ExternalTools.execute(...)。
        """
        ...

    def read_evidence(self, task_id: str, artifact_id: str) -> bytes:
        """接收evaluation/service.py:Evaluator.evaluate_case(...)通过read_evidence回调发送的task_id、artifact_id。
        只读取已交付给该任务评测的产物，将content返回给evaluation/service.py:Evaluator.evaluate_case(...)。
        """
        ...
