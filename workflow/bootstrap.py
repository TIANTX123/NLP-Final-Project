"""组装真实B/C/D；保留contracts和各Protocol，不注入任何模拟服务。"""

from dataclasses import dataclass, replace
import json
import os
import time
import sqlite3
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
from local_tools import DockerAppRunner, DockerGitRunner, GitRemote, GitCredentials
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


_docker_checks = {}

def docker_status(image="python:3.12-slim"):
    cached = _docker_checks.get(image)
    if cached and time.monotonic() - cached[0] < 30:
        return cached[1]
    result = _check_docker(image)
    _docker_checks[image] = (time.monotonic(), result)
    return result

def _check_docker(image):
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


def assemble_services(root, ids):
    """Receive trusted deployment config; expose only actually available backends."""
    scripts, execution = docker_status()
    apps, app_info = docker_status("nlp-c-app:local")
    git_ok, git_info = docker_status("nlp-c-git:local")
    remote = None
    url = os.environ.get("NLP_GIT_REPOSITORY_URL", "").strip()
    if url and git_ok:
        def credentials(_url):
            token = os.environ.get("NLP_GIT_TOKEN", "")
            if not token:
                raise OSError("未配置NLP_GIT_TOKEN。")
            return GitCredentials(os.environ.get("NLP_GIT_USERNAME", "x-access-token"), token)
        remote = GitRemote(url, credential_provider=credentials)
    database = Path(root) / 'state.sqlite3'
    backup = Path(root) / 'state-v1.1-backup.sqlite3'
    if database.exists() and not backup.exists():
        with sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True) as source:
            if source.execute('PRAGMA user_version').fetchone()[0] <= 4:
                with sqlite3.connect(backup) as destination:
                    source.backup(destination)
    services = create_services(root, ids, runner=DockerRunner() if scripts else None,
        app_runner=DockerAppRunner() if apps else None,
        git_runner=DockerGitRunner(remote=remote) if git_ok else None)
    external = services.external_tools(RuntimeExternalTools())
    capabilities = {"脚本测试与运行": execution,
        "持续运行的应用": "已启用：本机应用地址与持久业务数据" if apps else "未启用：Docker或nlp-c-app:local镜像未就绪",
        "Git发布": ("已启用：发布前绑定具体文件并请求批准" if remote else "仅本地提交；配置发布仓库及凭据后启用推送") if git_ok else "未启用：Docker或nlp-c-git:local镜像未就绪"}
    return services, external, capabilities


def rebind_services(runtime, ids):
    """Rebuild tools after team/session changes; retain the same persistent root."""
    services, external, capabilities = assemble_services(runtime.root, ids)
    runtime.services = services
    workflow = runtime.workflow
    from workflow.applications import ApplicationTools
    workflow.local, workflow.memory, workflow.external = ApplicationTools(workflow, services.local_tools), services.memory, external
    workflow.tools = {spec.name: (spec, service) for service in (workflow.local, workflow.external)
                      for spec in service.list_tools()}
    runtime.capabilities.update(capabilities)
    return services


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


def build_runtime(pack: ScenarioPack, root=None, *, persist_team=True):
    """接收页面角色包，组装真实B/C/D并将runtime返回streamlit_app.py。

    .env仅由agents/llm_client.py读取；密钥不写入角色配置、群聊或运行记录。
    """
    root = Path(root) if root is not None else PROJECT / "runs" / ("team-" + uuid4().hex)
    client = DeepSeekClient.from_env()
    # 代码/HTML生成比短聊天耗时长；socket超时仍由B有限重试。
    client.timeout_seconds = 120
    agents = DeepSeekAgentService(llm=client, pack=pack, max_retries=1, strict=True)
    services, external, backend_info = assemble_services(root, tuple(item.agent_id for item in agents.list_agents()))
    workflow = create_workflow(agents, services.local_tools, services.memory, external)
    conversation = workflow.open_conversation(USER, "group", (Participant(USER, "human"),
        *(Participant(item.agent_id, "agent") for item in agents.list_agents())))
    evaluator = RealEvaluator(agent_ids=tuple(item.agent_id for item in agents.list_agents()),
                              coordinator_id=pack.coordinator_id)
    capabilities = {"Agent决策": f"真实DeepSeek（{client.model}）", "文件": "真实文件、私有目录与产物快照",
                    "记忆": "持久化记忆", "搜索与下载": "联网搜索与下载；依赖网络及来源可用性",
                    **backend_info}
    runtime = Runtime(root, pack, agents, services, workflow, evaluator, conversation.conversation_id, capabilities)
    runtime.display_names = {role.agent_id: role.role for role in pack.roles}
    root.mkdir(parents=True, exist_ok=True)
    if persist_team:
        (root / "team.json").write_text(json.dumps({"scenario_id": pack.scenario_id, "title": pack.title,
            "coordinator_id": pack.coordinator_id,
            "roles": [dict(agent_id=item.agent_id, role=item.role, prompt=item.prompt,
                           capabilities=list(item.capabilities)) for item in pack.roles]},
            ensure_ascii=False, indent=2), encoding="utf-8")
    return runtime


def update_team(runtime, pack):
    """接收聊天识别出的新角色包；在任务结束后更新团队，保留群聊、产物和记忆。"""
    if any(run.status not in {"completed", "partial", "failed", "cancelled"}
           for run in runtime.workflow.runs.values()):
        raise ValueError("请先完成当前任务，再调整团队成员。")
    # 旧身份仍供历史记忆展示使用；本轮协作者只来自新pack。
    old_ids = tuple(runtime.services.local_tools._workspaces)
    ids = tuple(dict.fromkeys((*old_ids, *(role.agent_id for role in pack.roles))))
    services = rebind_services(runtime, ids)
    workflow = runtime.workflow
    runtime.agents.load_pack(pack)
    workflow.directory = {agent.agent_id: agent for agent in runtime.agents.list_agents()}
    workflow.conversations[runtime.group_id] = replace(workflow.conversations[runtime.group_id],
        participants=(Participant(USER, "human"), *(Participant(r.agent_id, "agent") for r in pack.roles)))
    workflow.memory = services.memory
    workflow.tools = {spec.name: (spec, service) for service in (workflow.local, workflow.external)
                      for spec in service.list_tools()}
    runtime.services, runtime.pack = services, pack
    runtime.display_names = {**getattr(runtime, "display_names", {}), **{r.agent_id: r.role for r in pack.roles}}
    runtime.evaluator = RealEvaluator(agent_ids=tuple(r.agent_id for r in pack.roles), coordinator_id=pack.coordinator_id)
    (runtime.root / "team.json").write_text(json.dumps({"title": pack.title,
        "coordinator_id": pack.coordinator_id, "roles": [dict(agent_id=r.agent_id, role=r.role,
        prompt=r.prompt, capabilities=list(r.capabilities)) for r in pack.roles]},
        ensure_ascii=False, indent=2), encoding="utf-8")
    return runtime
