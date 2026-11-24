"""Agent-owned application lifecycle and explicit task-bound data exports."""

import base64
from hashlib import sha256
import json
from pathlib import PurePosixPath
import re
import time
from uuid import uuid4

from contracts import ToolResult
from local_tools._file_lock import resource_lock
from local_tools.sandbox import AccessDenied, path_parts, relative_parts


APP_TOOLS = {
    "start_app": ("持续运行自己的 Python HTTP 应用（PORT=8080、DATA_DIR=/data），返回本机 URL。正式启动前须协调者登记，使用返回的固定app_id与指定发布者；测试必须purpose=test且使用独立编号。同一Agent和app_id保留数据；更新代码须先停止，不能改编号来升级。",
                  ("app_id", "script")),
    "app_status": ("核查自己的应用是否运行、访问地址及数据是否保留；每次核查使用新 action_id。", ("app_id",)),
    "stop_app": ("停止自己的应用并保留代码和业务数据，之后可用同一 app_id 启动。", ("app_id",)),
    "export_app_data": ("从已停止的自有应用导出 .json/.csv 或 .sqlite3（转为 JSON），生成本任务新产物；不覆盖 output。",
                        ("app_id", "path", "output")),
}


class AppService:
    def __init__(self, storage, runner):
        self.storage, self.runner = storage, runner
        self.locks = storage.root / "app-locks"
        self.locks.mkdir(mode=0o700, exist_ok=True)
        if self.locks.is_symlink():
            raise AccessDenied("应用锁目录不能是链接。")

    def execute(self, workspace, request):
        args, name, agent = request.arguments, request.tool_name, workspace.agent_id
        app_id = args["app_id"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", app_id):
            raise ValueError("app_id 必须为 1–64 位字母、数字、下划线或短横线，首位为字母或数字。")
        # Lock the Agent's app directory too, so the per-Agent quota is race-free.
        lock_name = sha256(agent.encode()).hexdigest() + ".lock"
        with resource_lock(self.locks, lock_name, time.monotonic() + 65):
            with self.storage.transaction() as db:
                old = db.execute("SELECT * FROM applications WHERE agent_id=? AND app_id=?",
                                 (agent, app_id)).fetchone()
                row = dict(old) if old is not None else None
            if name == "start_app":
                result = self._start(workspace, request, row)
                return ToolResult(request.task_id, request.action_id, "succeeded", result)
            if row is None:
                raise AccessDenied("当前 Agent 没有该应用。")
            if name == "app_status":
                result = self.runner.status(row)
            elif name == "stop_app":
                result = self.runner.stop(row)
            else:
                relative_parts(args["path"])
                extension = PurePosixPath(args["path"]).suffix
                if extension not in {".json", ".csv", ".sqlite3"}:
                    raise ValueError("应用数据仅导出 .json/.csv/.sqlite3。")
                path_parts(args["output"])
                expected = ".json" if extension == ".sqlite3" else extension
                if PurePosixPath(args["output"]).suffix != expected:
                    raise ValueError("output 扩展名须与导出格式一致；SQLite 使用 .json。")
                with self.storage.transaction():
                    try:
                        workspace._read_file(args["output"])
                    except FileNotFoundError:
                        pass
                    else:
                        raise FileExistsError("导出目标已存在，请选择新的 output。")
                content = self.runner.export(row, args["path"], workspace._max_file_bytes)
                with self.storage.transaction() as db:
                    ref = workspace._write(db, args["output"], content, "create", request.task_id)
                return ToolResult(request.task_id, request.action_id, "succeeded",
                                  {"app_id": app_id, "source_path": args["path"]}, (ref,))
            return ToolResult(request.task_id, request.action_id, "succeeded", dict(result,**self._provenance(row)))

    @staticmethod
    def _provenance(row):
        from local_tools.provenance import source_manifest
        spec=json.loads(row['spec_json'])
        return {'code_version':row['fingerprint'],'source_manifest':source_manifest({p:base64.b64decode(v) for p,v in spec['files'].items()})}

    def _start(self, workspace, request, row):
        args = request.arguments
        path_parts(args["script"])
        if not args["script"].endswith(".py"):
            raise ValueError("应用入口必须为 .py 脚本。")
        with self.storage.transaction():
            files = workspace._execution_snapshot(args["script"], files=args.get("files"))
        spec = {"script": args["script"],
                "files": {p: base64.b64encode(value).decode("ascii") for p, value in files.items()}}
        encoded = json.dumps(spec, sort_keys=True, separators=(",", ":"))
        fingerprint = sha256(encoded.encode()).hexdigest()
        if row is not None:
            info = self.runner.container(row)
            if info is not None and (info["State"]["Running"] or info["State"]["Restarting"]):
                if row["fingerprint"] != fingerprint:
                    raise ValueError("运行中的应用代码已变化，请先 stop_app，再 start_app。")
        else:
            with self.storage.transaction() as db:
                count = db.execute("SELECT COUNT(*) FROM applications WHERE agent_id=?",
                                   (workspace.agent_id,)).fetchone()[0]
            if count >= self.runner.max_apps:
                raise ValueError("已达到本 Agent 的持久应用数量上限，请复用已有 app_id。")
            row = {"agent_id": workspace.agent_id, "app_id": args["app_id"],
                   "resource_id": uuid4().hex, "image_id": self.runner.image_id(), "initialized": 0}
        row.update(source_task_id=request.task_id, spec_json=encoded, fingerprint=fingerprint)
        # Freeze identity and intent before Docker mutations. An interrupted action
        # remains unknown in the existing operations journal; app_status reconciles it.
        with self.storage.transaction() as db:
            db.execute("INSERT INTO applications VALUES (:agent_id,:app_id,:resource_id,:image_id,"
                       ":initialized,:source_task_id,:spec_json,:fingerprint) "
                       "ON CONFLICT(agent_id,app_id) DO UPDATE SET source_task_id=excluded.source_task_id,"
                       "spec_json=excluded.spec_json,fingerprint=excluded.fingerprint", row)
        self.runner.ensure_volumes(row)
        with self.storage.transaction() as db:
            db.execute("UPDATE applications SET initialized=1 WHERE agent_id=? AND app_id=?",
                       (workspace.agent_id, args["app_id"]))
        row["initialized"] = 1
        return dict(self.runner.start(row, spec),**self._provenance(row))
