"""内部交接策略：权限由后端检查，模型文案不充当授权开关。"""

from pathlib import PurePosixPath


def sharing_permission(workflow, run, request):
    args = request.arguments
    receiver = args.get("receiver")
    if receiver not in workflow._agent_ids(run.group_id) or receiver == request.agent_id:
        raise PermissionError("接收方必须是当前团队中的其他成员。")
    artifact_id = args.get("artifact_id")
    # 实际读取能力检查，不相信模型声称的文件归属。
    workflow.local.workspace_for(request.agent_id).read_artifact(artifact_id)
    scope = workflow.artifact_scopes.get(artifact_id, "unknown")
    return scope == "team"


def sharing_description(workflow, request):
    ref = next((ref for run in workflow.runs.values() for record in run.operations
                for ref in record.result.artifacts if ref.artifact_id == request.arguments.get("artifact_id")), None)
    name = PurePosixPath(ref.name).name if ref else "该文件"
    sender = workflow.directory[request.agent_id].role
    receiver = workflow.directory[request.arguments["receiver"]].role
    return f"{sender}将{name}交给{receiver}审阅（创建副本，不修改原文件）。"
