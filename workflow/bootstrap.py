"""组装真实B/C/D；保留contracts和各Protocol，不注入任何模拟服务。"""

from dataclasses import dataclass
import json
from pathlib import Path
import shutil
import subprocess
from uuid import uuid4

from agents.llm_client import DeepSeekClient
from agents.roles import RoleConfig, ScenarioPack
from agents.service import DeepSeekAgentService
from contracts import Participant, ToolResult
from evaluation.service import RealEvaluator
from external_tools.service import RealExternalTools
from local_tools.docker_runner import DockerRunner
from local_tools.services import CServices, create_services
from workflow.engine import create_workflow


USER = "user"
PROJECT = Path(__file__).resolve().parents[1]


def role_presets():
    """接收agents/midtest_roles.json，返回角色配置给streamlit_app.py。"""
    return json.loads((PROJECT / "agents" / "midtest_roles.json").read_text(encoding="utf-8"))


def pack_from_dict(data):
    """接收页面编辑的角色信息，返回B的ScenarioPack；任务文字另由start_task接收。"""
    roles = tuple(RoleConfig(item["agent_id"], item["role"], item["prompt"],
                             tuple(item.get("capabilities", ()))) for item in data["roles"])
    if not 2 <= len(roles) <= 8 or any(item.agent_id == USER for item in roles):
        raise ValueError("请配置2至8个Agent，Agent编号不能为user。")
    return ScenarioPack.from_roles(roles, coordinator_id=data["coordinator_id"],
        scenario_id=data.get("scenario_id", "custom"), title=data.get("title", "自定义团队"))


def docker_status(image="python:3.12-slim"):
    """确认Docker和镜像可用后才向B开放代码执行工具。"""
    if not shutil.which("docker"):
        return False, "未安装Docker，脚本执行不可用。"
    try:
        result = subprocess.run(["docker", "image", "inspect", image], capture_output=True,
                                timeout=6, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            return False, f"Docker未启动或缺少{image}镜像，脚本执行不可用。"
    except (OSError, subprocess.TimeoutExpired):
        return False, "Docker检查失败，脚本执行不可用。"
    return True, f"Docker真实隔离执行（{image}，断网）"


class _TaskWorkspace:
    """D仍使用WorkspaceAccess接口；下载路径由A绑定当前任务，避免覆盖历史文件。"""

    def __init__(self, workspace, task_id):
        self.workspace, self.task_id = workspace, task_id

    def read_artifact(self, artifact_id):
        return self.workspace.read_artifact(artifact_id)

    def write_file(self, relative_path, content):
        return self.workspace.write_file(f"tasks/{self.task_id}/{relative_path}", content)

    def run_command(self, argv, timeout_seconds):
        return self.workspace.run_command(argv, timeout_seconds)


class RuntimeExternalTools(RealExternalTools):
    """真实网络工具。未配置的Git不对B开放，也不返回虚构的提交编号。"""

    def list_tools(self):
        return tuple(spec for spec in super().list_tools() if spec.name in {"search", "download"})

    def execute(self, request, workspace):
        if request.tool_name not in {item.name for item in self.list_tools()}:
            return ToolResult(request.task_id, request.action_id, "failed", {},
                              error="该工具尚未配置，未执行。")
        return super().execute(request, _TaskWorkspace(workspace, request.task_id))


@dataclass
class Runtime:
    root: Path
    pack: ScenarioPack
    agents: DeepSeekAgentService
    services: CServices
    workflow: object
    evaluator: RealEvaluator
    group_id: str
    capabilities: dict[str, str]


def build_runtime(pack: ScenarioPack, root=None):
    """接收页面角色包，组装真实B/C/D并将runtime返回streamlit_app.py。

    .env仅由agents/llm_client.py读取；密钥不写入角色配置、群聊或运行记录。
    """
    root = Path(root) if root is not None else PROJECT / "runs" / ("team-" + uuid4().hex)
    client = DeepSeekClient.from_env()
    client.timeout_seconds = 30
    agents = DeepSeekAgentService(llm=client, pack=pack, max_retries=1, strict=True)
    enabled, execution = docker_status()
    services = create_services(root, tuple(item.agent_id for item in agents.list_agents()),
                               runner=DockerRunner() if enabled else None)
    workflow = create_workflow(agents, services.local_tools, services.memory, RuntimeExternalTools())
    conversation = workflow.open_conversation(USER, "group", (Participant(USER, "human"),
        *(Participant(item.agent_id, "agent") for item in agents.list_agents())))
    evaluator = RealEvaluator(agent_ids=tuple(item.agent_id for item in agents.list_agents()),
                              coordinator_id=pack.coordinator_id)
    capabilities = {"Agent决策": f"真实DeepSeek（{client.model}）", "文件": "真实文件、私有目录与产物快照",
                    "记忆": "C的真实持久化记忆", "搜索与下载": "D的真实联网工具；依赖网络及来源可用性",
                    "脚本测试与运行": execution, "Git发布": "未启用：C/D命令约定与发布环境仍待接通",
                    "持续运行的应用": "未启用：当前脚本工具执行后退出"}
    runtime = Runtime(root, pack, agents, services, workflow, evaluator, conversation.conversation_id, capabilities)
    root.mkdir(parents=True, exist_ok=True)
    (root / "team.json").write_text(json.dumps({"scenario_id": pack.scenario_id, "title": pack.title,
        "coordinator_id": pack.coordinator_id,
        "roles": [dict(agent_id=item.agent_id, role=item.role, prompt=item.prompt,
                       capabilities=list(item.capabilities)) for item in pack.roles]},
        ensure_ascii=False, indent=2), encoding="utf-8")
    return runtime
