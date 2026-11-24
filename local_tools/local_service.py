"""Persistent implementation of C's file and artifact tools."""

from dataclasses import asdict
import json
from pathlib import Path
import sqlite3
from typing import Iterable
from uuid import uuid4

from contracts import ArtifactRef, TaskRun, ToolRequest, ToolResult, ToolSpec
from local_tools.sandbox import AccessDenied, FileWorkspace, path_parts
from local_tools.storage import Storage
from local_tools.docker_runner import DockerRunner, SandboxUnavailable
from local_tools.git_runner import DockerGitRunner
from local_tools.git_service import GitService
from local_tools.app_runner import DockerAppRunner
from local_tools.app_service import AppService, APP_TOOLS


TOOLS = {
    "create_file": ("创建 UTF-8 .md/.txt/.html 文档、.json/.csv 数据或 .py 脚本；已有文件不会被覆盖。", ("path", "text")),
    "read_file": ("读取当前 Agent 的工作文件。", ("path",)),
    "list_files": ("分页列出当前 Agent 的一个目录及最新保存的产物引用。prefix 为空字符串表示根目录；按返回的目录逐层查看历史任务。",
                   ("prefix",)),
    "update_file": ("修改已有文件并生成新的产物快照。", ("path", "text")),
    "delete_file": ("删除工作文件，保留已生成的产物快照。", ("path",)),
    "read_artifact": ("读取当前 Agent 拥有的不可变产物快照。", ("artifact_id",)),
    "reuse_artifact": ("将自己拥有的历史产物复制为本任务的新产物；path 为新路径，不覆盖已有文件，不能改变扩展名。",
                      ("artifact_id", "path")),
    "share_artifact": ("将拥有的产物副本交给已配置的接收 Agent，不覆盖同名文件。",
                       ("artifact_id", "receiver")),
    "inspect_input": ("统计 UTF-8 文本的行数、空行、空白和大小写情况。", ("path",)),
    "test_script": ("Python单元测试的标准入口，返回真实结构化测试计数。通用程序须传test_file；script、path、test_file均相对Agent工作区根，不能相对脚本目录。例如script=tasks/<task_id>/app.py，path和test_file均为tasks/<task_id>/test_app.py。子目录中的测试文件不能只写test_app.py，不用run_script报告文字代替计数。仅不传test_file时使用原clean(text)约定。",
                    ("script", "path")),
    "run_script": ("在断网容器运行脚本并交付指定输出。默认调用 clean(text)；mode=cli 按脚本、输入路径、输出路径运行。",
                   ("script", "path")),
}
TOOLS.update(APP_TOOLS)
SCRIPT_TOOLS = {"test_script", "run_script"}
OPTIONAL_FIELDS = {"test_script": ("test_file", "files"), "run_script": ("mode", "output", "files"),
                   "list_files": ("after", "limit"), "start_app": ("files", "purpose")}


def _field_schema(field):
    if field == "purpose":
        return {"type":"string", "enum":["production","test"]}
    if field == "files":
        return {"type": "array", "items": {"type": "string"}, "maxItems": 128,
                "uniqueItems": True,
                "description": "可选的完整依赖文件清单；指定后仅打包清单及 script/path/test_file/已有 output。省略时打包脚本所在 tasks/<key>，旧式路径则打包整个工作空间。"}
    if field == "limit":
        return {"type": "integer", "minimum": 1, "maximum": 100, "default": 50}
    if field == "mode":
        return {"type": "string", "enum": ["clean", "cli"]}
    return {"type": "string"}


def _validate_arguments(name, arguments):
    fields = TOOLS[name][1]
    if (not isinstance(arguments, dict)
            or not set(fields) <= set(arguments) <= set(fields) | set(OPTIONAL_FIELDS.get(name, ()))):
        raise ValueError("工具参数必须符合 ToolSpec 的必填/可选字段。")
    for field, value in arguments.items():
        if field == "files":
            if (not isinstance(value, list) or len(value) > 128
                    or any(not isinstance(path, str) for path in value)
                    or len(set(value)) != len(value)):
                raise ValueError("files 必须为不超过 128 项的不重复路径数组。")
            for path in value:
                path_parts(path)
        elif field == "limit":
            if type(value) is not int or not 1 <= value <= 100:
                raise ValueError("limit 必须为 1–100 的整数。")
        elif not isinstance(value, str):
            raise ValueError("该工具字段必须为字符串。")


def _identifier(value: str) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or any(
        ord(char) < 32 for char in value
    ):
        raise ValueError("标识必须为非空字符串，长度不超过 256，且不含控制字符。")
    value.encode("utf-8")


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                      allow_nan=False)


def _result(raw: str) -> ToolResult:
    values = json.loads(raw)
    values["artifacts"] = tuple(ArtifactRef(**ref) for ref in values["artifacts"])
    return ToolResult(**values)


class FileLocalTools:
    """Trusted A/D entry point; identities must come from A, not model arguments.

    agent_ids is the explicit sharing domain. A remains responsible for task and
    conversation authorization. Construct separate services for separate domains.
    """

    def __init__(self, root: str | Path, agent_ids: Iterable[str], *,
                 max_file_bytes: int = 2 * 1024 * 1024,
                 runner: DockerRunner | None = None,
                 git_runner: DockerGitRunner | None = None,
                 app_runner: DockerAppRunner | None = None) -> None:
        if isinstance(agent_ids, str):
            raise ValueError("agent_ids 必须是 Agent 标识集合。")
        ids = tuple(agent_ids)
        for agent_id in ids:
            _identifier(agent_id)
        if not ids or len(set(ids)) != len(ids):
            raise ValueError("Agent 标识集合不能为空或包含重复项。")
        if type(max_file_bytes) is not int or max_file_bytes <= 0:
            raise ValueError("max_file_bytes 必须为正整数。")
        self._storage = Storage(root)
        self._runner = runner
        self._apps = AppService(self._storage, app_runner) if app_runner is not None else None
        git_service = GitService(self._storage, git_runner) if git_runner is not None else None
        self._workspaces = {
            agent_id: FileWorkspace(self._storage, agent_id, max_file_bytes, runner, git_service)
            for agent_id in ids
        }

    def list_tools(self) -> tuple[ToolSpec, ...]:
        # New dictionaries on every call prevent callers from changing validation.
        return tuple(ToolSpec(name, description, {
            "type": "object",
            "properties": {field: _field_schema(field)
                           for field in (*fields, *OPTIONAL_FIELDS.get(name, ()))},
            "required": list(fields),
            "additionalProperties": False,
        }, False) for name, (description, fields) in TOOLS.items()
            if (self._runner is not None or name not in SCRIPT_TOOLS)
            and (self._apps is not None or name not in APP_TOOLS))

    def workspace_for(self, agent_id: str) -> FileWorkspace:
        _identifier(agent_id)
        if agent_id not in self._workspaces:
            raise AccessDenied("Agent 未在当前服务中登记。")
        return self._workspaces[agent_id]

    @staticmethod
    def _failure(request: ToolRequest, status: str, message: str) -> ToolResult:
        return ToolResult(request.task_id, request.action_id, status, {}, error=message)

    def execute(self, request: ToolRequest) -> ToolResult:
        try:
            for value in (request.task_id, request.subtask_id, request.action_id, request.agent_id):
                _identifier(value)
            self.workspace_for(request.agent_id)
            if request.tool_name not in TOOLS:
                raise ValueError("未知或尚未实现的本地工具。")
            _validate_arguments(request.tool_name, request.arguments)
            # Copy arguments, since frozen dataclasses still contain mutable dictionaries.
            request = ToolRequest(request.task_id, request.subtask_id, request.action_id,
                                  request.agent_id, request.tool_name, json.loads(_json(request.arguments)))
            encoded = _json(asdict(request))
        except PermissionError as error:
            return self._failure(request, "denied", str(error))
        except (ValueError, TypeError) as error:
            return self._failure(request, "failed", str(error))

        try:
            # Persist intent before any filesystem mutation. A crash leaves an unknown
            # action, which must not be blindly replayed after restart.
            with self._storage.transaction() as db:
                old = db.execute("SELECT * FROM operations WHERE task_id = ? AND action_id = ?",
                                 (request.task_id, request.action_id)).fetchone()
                if old is not None:
                    if old["request_json"] != encoded:
                        return self._failure(request, "denied", "action_id 已绑定其他请求，不能更改参数或身份。")
                    if old["result_json"] is None:
                        return self._failure(request, "unknown", "操作仍在执行或曾被中断；请核查工作空间后使用新的 action_id。")
                    return _result(old["result_json"])
                db.execute("INSERT INTO operations VALUES (?, ?, ?, NULL)",
                           (request.task_id, request.action_id, encoded))
            if request.tool_name in SCRIPT_TOOLS or request.tool_name in APP_TOOLS:
                # Container runtime is deliberately outside the SQLite write lock:
                # unrelated Agents can keep working while this script executes.
                try:
                    if request.tool_name in APP_TOOLS:
                        if self._apps is None:
                            raise SandboxUnavailable("未配置 DockerAppRunner，不能管理应用。")
                        result = self._apps.execute(self.workspace_for(request.agent_id), request)
                    else:
                        result = self._execute_script(request)
                except PermissionError as error:
                    result = self._failure(request, "denied", str(error))
                except (ValueError, FileNotFoundError, FileExistsError, SandboxUnavailable) as error:
                    result = self._failure(request, "failed", str(error))
                with self._storage.transaction() as db:
                    db.execute("UPDATE operations SET result_json = ? WHERE task_id = ? AND action_id = ?",
                               (_json(asdict(result)), request.task_id, request.action_id))
                return result
            with self._storage.transaction() as db:
                db.execute("SAVEPOINT action")
                try:
                    result = self._dispatch(db, request)
                except AccessDenied as error:
                    db.execute("ROLLBACK TO action")
                    result = self._failure(request, "denied", str(error))
                except (ValueError, FileNotFoundError, FileExistsError, UnicodeError) as error:
                    db.execute("ROLLBACK TO action")
                    result = self._failure(request, "failed", str(error))
                db.execute("RELEASE action")
                db.execute("UPDATE operations SET result_json = ? WHERE task_id = ? AND action_id = ?",
                           (_json(asdict(result)), request.task_id, request.action_id))
            return result
        except (OSError, sqlite3.Error):
            # Files and SQLite are not a single atomic transaction. Preserve the
            # pending journal on uncertain IO failures instead of retrying a write.
            message = ("应用操作结果未能确认；请用新的 action_id 调用 app_status 核查，勿盲目重试。"
                       if request.tool_name in APP_TOOLS else
                       "存储操作未能确认完成；请检查运行目录与操作记录，勿直接重试副作用。")
            return self._failure(request, "unknown", message)

    def _dispatch(self, db, request: ToolRequest) -> ToolResult:
        workspace = self.workspace_for(request.agent_id)
        name, args = request.tool_name, request.arguments
        data, artifacts = {}, ()
        if name in {"create_file", "update_file"}:
            ref = workspace._write(db, args["path"], args["text"].encode("utf-8"),
                                   "create" if name == "create_file" else "update", request.task_id)
            artifacts = (ref,)
        elif name in {"read_file", "inspect_input"}:
            content = workspace._read_file(args["path"])
            text = content.decode("utf-8")
            if name == "read_file":
                data = {"text": text}
            else:
                lines = text.splitlines()
                blanks = sum(not line.strip() for line in lines)
                data = {"line_count": len(lines), "blank_line_count": blanks,
                        "has_blank_lines": bool(blanks), "byte_count": len(content),
                        "has_surrounding_whitespace": any(line != line.strip() for line in lines),
                        "has_uppercase": any(char.isupper() for char in text)}
        elif name == "delete_file":
            workspace._delete(args["path"])
        elif name == "read_artifact":
            data = {"text": workspace._read_artifact(db, args["artifact_id"]).decode("utf-8")}
        elif name == "list_files":
            entries, after = workspace._list_files(args["prefix"], args.get("after", ""), args.get("limit", 50))
            for entry in entries:
                if entry["kind"] == "file":
                    row = db.execute("SELECT artifact_id, source_task_id FROM artifacts "
                                     "WHERE owner_agent_id=? AND name=? ORDER BY rowid DESC LIMIT 1",
                                     (workspace.agent_id, entry["path"])).fetchone()
                    entry["latest_artifact_id"] = row["artifact_id"] if row else None
                    entry["source_task_id"] = row["source_task_id"] if row else None
            data = {"entries": entries, "next_after": after}
        elif name == "reuse_artifact":
            content = workspace._read_artifact(db, args["artifact_id"])
            original, _, _ = self._storage.artifact(db, args["artifact_id"])
            path_parts(args["path"])
            if Path(original.name).suffix != Path(args["path"]).suffix:
                raise ValueError("复用产物必须保留原文件扩展名。")
            artifacts = (workspace._write(db, args["path"], content, "create", request.task_id),)
            data = {"source_artifact_id": original.artifact_id}
        elif name == "share_artifact":
            receiver = self.workspace_for(args["receiver"])
            if receiver.agent_id == workspace.agent_id:
                raise ValueError("接收方必须是另一位已登记的 Agent。")
            content = workspace._read_artifact(db, args["artifact_id"])
            original, _, _ = self._storage.artifact(db, args["artifact_id"])
            # A unique directory avoids overwriting a receiver's work or earlier handoffs.
            destination = f"handoffs/{uuid4().hex}/{Path(original.name).name}"
            artifacts = (receiver._write(db, destination, content, "create", request.task_id),)
        return ToolResult(request.task_id, request.action_id, "succeeded", data, artifacts)

    def _execute_script(self, request: ToolRequest) -> ToolResult:
        if self._runner is None:
            raise SandboxUnavailable("未配置 DockerRunner，无法运行脚本。")
        workspace, args = self.workspace_for(request.agent_id), request.arguments
        script, input_path = args["script"], args["path"]
        path_parts(script)
        path_parts(input_path)
        if not script.endswith(".py"):
            raise ValueError("script 必须是 .py 文件。")
        testing = request.tool_name == "test_script"
        config = {"mode": "test" if testing else args.get("mode", "clean"),
                  "script": script, "path": input_path}
        if not testing and config["mode"] not in {"clean", "cli"}:
            raise ValueError("mode 必须为 clean 或 cli。")
        test_file = args.get("test_file")
        if test_file is not None:
            path_parts(test_file)
            if not test_file.endswith(".py"):
                raise ValueError("test_file 必须是 .py 文件。")
            config["test_file"] = test_file
        output = args.get("output", "cleaned.txt" if config["mode"] == "clean" else "output.txt")
        if not testing:
            path_parts(output)
            if output in {script, input_path}:
                raise ValueError("输出不能覆盖本次运行的脚本或输入。")
            config["output"] = output
        with self._storage.transaction():
            try:
                files = workspace._execution_snapshot(script, (input_path, *((test_file,) if test_file else ())),
                                                      args.get("files"), None if testing else output)
            except FileNotFoundError as error:
                required={'script':script,'path':input_path,**({'test_file':test_file} if test_file else {})}
                for field,relative in required.items():
                    try:workspace._read_file(relative)
                    except FileNotFoundError:
                        hint=(f'；若测试文件与脚本同目录，请明确传{(Path(script).parent / Path(relative).name).as_posix()}'
                              if field=='test_file' and '/' not in relative else '')
                        raise FileNotFoundError(f'{request.tool_name}.{field}找不到工作区文件：{relative}。路径必须相对Agent工作区根，不相对脚本目录{hint}；本次未执行，不自动改选文件。') from error
                raise
        for path in (script, input_path, *((test_file,) if test_file else ())):
            if path not in files:
                raise FileNotFoundError(f"执行所需文件不存在：{path}")
        execution = self._runner.run(files, config, output_paths=() if testing else (output,),
                                     max_file_bytes=workspace._max_file_bytes)
        command = execution.command
        data = asdict(command)
        from local_tools.provenance import source_manifest,source_version
        tracked={name:content for name,content in files.items() if Path(name).suffix.lower() in {'.py','.js','.html','.css','.json','.toml','.ini','.cfg'} or name in {script,input_path,test_file}}
        data['source_manifest']=source_manifest(tracked)
        data['code_version']=source_version(data['source_manifest'])
        if testing:
            metadata = execution.metadata
            keys = ("tests_run", "tests_passed", "tests_failed", "tests_errors", "tests_skipped",
                    "expected_failures", "unexpected_successes")
            valid = all(type(metadata.get(key)) is int and metadata[key] >= 0 for key in keys)
            if valid:
                data.update({key: metadata[key] for key in keys})
                if not test_file and metadata["tests_failed"]:
                    data["fix"] = "inspect_format"
            if command.exit_code == 0 and (not valid or metadata["tests_passed"] == 0
                                          or any(metadata[key] for key in ("tests_failed", "tests_errors", "unexpected_successes"))):
                return ToolResult(request.task_id, request.action_id, "failed", data,
                                  error="未获得至少一项真实通过的测试，或测试结果不完整。")
        if command.exit_code != 0 or command.timed_out:
            return ToolResult(request.task_id, request.action_id, "failed", data,
                              error="脚本执行超时。" if command.timed_out else command.stderr[-4096:] or "脚本执行失败。")
        artifacts = ()
        if not testing:
            if output not in execution.outputs:
                raise ValueError("脚本未产生指定输出文件。")
            with self._storage.transaction() as db:
                try:
                    current = workspace._read_file(output)
                except FileNotFoundError:
                    current = None
                if current != files.get(output):
                    raise ValueError("运行期间输出路径已被其他操作修改；结果未覆盖，请使用新路径重试。")
                ref = workspace._write(db, output, execution.outputs[output],
                                       "create" if current is None else "update", request.task_id)
                artifacts = (ref,)
        return ToolResult(request.task_id, request.action_id, "succeeded", data, artifacts)

    def publish_run(self, run: TaskRun) -> None:
        """Trusted A/assembly hook; never exposed in list_tools().

        The TaskRun is an authenticated workflow record, NOT model-supplied JSON.
        Successful tool records establish provenance for externally written files.
        """
        _identifier(run.task_id)
        if run.status not in {"completed", "partial", "failed", "cancelled"}:
            raise ValueError("只能登记已经结束的任务。")
        if len({ref.artifact_id for ref in run.artifacts}) != len(run.artifacts):
            raise ValueError("交付产物不能重复。")
        manifest = _json(sorted((asdict(ref) for ref in run.artifacts),
                                key=lambda ref: ref["artifact_id"]))
        with self._storage.transaction() as db:
            previous = db.execute("SELECT manifest_json FROM publications WHERE task_id = ?",
                                  (run.task_id,)).fetchone()
            if previous is not None:
                if previous[0] != manifest:
                    raise PermissionError("任务已交付，不能替换已登记的产物集合。")
                return
            steps = {step.subtask_id: step for step in run.subtasks if step.task_id == run.task_id}
            # 已登记团队成员可接收副本，不要求接收方已被分配独立子任务。
            # A仍须在执行share_artifact前检查当前群聊成员。
            participants = set(self._workspaces)
            candidates = {}
            for record in run.tool_records:
                request, result = record.request, record.result
                if (request.task_id != run.task_id or result.task_id != run.task_id
                        or request.action_id != result.action_id):
                    raise ValueError("工具记录的任务或操作编号不匹配。")
                if result.status != "succeeded":
                    continue
                step = steps.get(request.subtask_id)
                if step is None or step.assignee_id != request.agent_id:
                    raise PermissionError("工具执行者与任务步骤不匹配。")
                self.workspace_for(request.agent_id)
                local_record = db.execute(
                    "SELECT request_json, result_json FROM operations WHERE task_id = ? AND action_id = ?",
                    (run.task_id, request.action_id),
                ).fetchone()
                if request.tool_name in TOOLS or local_record is not None:
                    if (local_record is None or local_record[0] != _json(asdict(request))
                            or local_record[1] != _json(asdict(result))):
                        raise PermissionError("本地工具记录与 C 保存的执行结果不一致。")
                for ref in result.artifacts:
                    stored, _, source = self._storage.artifact(db, ref.artifact_id)
                    if stored != ref:
                        raise PermissionError("产物引用与存储记录不一致。")
                    expected_owner = (request.arguments.get("receiver")
                                      if request.tool_name == "share_artifact" else request.agent_id)
                    if ref.owner_agent_id != expected_owner or ref.owner_agent_id not in participants:
                        raise PermissionError("产物归属与工具记录不一致。")
                    if source not in (None, run.task_id):
                        raise PermissionError("产物来自其他任务，须先显式生成本任务的副本。")
                    candidates[ref.artifact_id] = stored
            for ref in run.artifacts:
                if candidates.get(ref.artifact_id) != ref:
                    raise PermissionError("最终产物缺少本任务成功工具记录的支持。")
            db.execute("INSERT INTO publications VALUES (?, ?)", (run.task_id, manifest))
            for ref in run.artifacts:
                db.execute("UPDATE artifacts SET source_task_id = ? WHERE artifact_id = ? AND source_task_id IS NULL",
                           (run.task_id, ref.artifact_id))
                db.execute("INSERT INTO evidence VALUES (?, ?)", (run.task_id, ref.artifact_id))

    def read_evidence(self, task_id: str, artifact_id: str) -> bytes:
        _identifier(task_id)
        _identifier(artifact_id)
        with self._storage.transaction() as db:
            row = db.execute("SELECT 1 FROM evidence WHERE task_id = ? AND artifact_id = ?",
                             (task_id, artifact_id)).fetchone()
            if row is None:
                raise PermissionError("该产物尚未交付给指定任务。")
            return self._storage.artifact(db, artifact_id)[1]
