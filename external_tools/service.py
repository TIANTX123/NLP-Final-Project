"""D的接口：联网搜索、数据获取和Git操作。"""

from typing import Protocol

from contracts import ToolRequest, ToolResult, ToolSpec
from local_tools.workspace import WorkspaceAccess


class ExternalTools(Protocol):
    def list_tools(self) -> tuple[ToolSpec, ...]:
        """将external_specs返回给workflow/engine.py:Workflow.run_until_blocked(...)。
        覆盖搜索、数据获取、Git提交和GitHub推送，并标明哪些工具需要授权。
        """
        ...

    def execute(self, request: ToolRequest, workspace: WorkspaceAccess) -> ToolResult:
        """接收workflow/engine.py:Workflow.run_until_blocked(...)发送的request、workspace。
        将artifact_id发送到local_tools/workspace.py:WorkspaceAccess.read_artifact(...)，接收content。
        将relative_path、content发送到local_tools/workspace.py:WorkspaceAccess.write_file(...)，接收artifact。
        将argv、timeout_seconds发送到local_tools/workspace.py:WorkspaceAccess.run_command(...)，接收command_result。
        根据工具类型选择上述调用，将状态、来源、提交编号、远端确认、产物或错误写入result，
        连同原task_id、action_id返回给workflow/engine.py:Workflow.run_until_blocked(...)。
        """
        ...
