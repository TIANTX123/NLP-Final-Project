"""本地会话快照；只还原白名单数据，禁止pickle和自动重放未确认操作。"""
from contextlib import contextmanager
from dataclasses import fields, is_dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import threading
import time
from uuid import uuid4

import contracts
from workflow.runtime import RunState, Waiting, FINISHED_TASKS
from workflow.errors import SessionSaveError

_types = {name: value for name, value in vars(contracts).items()
          if isinstance(value, type) and is_dataclass(value)}
_types.update(RunState=RunState, Waiting=Waiting)
_mutex = threading.RLock()
_local = threading.local()


def replace_snapshot(source, destination):
    delays = (.05, .1, .2)
    for attempt in range(4):
        try:
            os.replace(source, destination)
            return
        except OSError as error:
            if getattr(error, "winerror", None) not in {5, 32, 33} or attempt == 3:
                raise
            time.sleep(delays[attempt])


def encode(value):
    if is_dataclass(value):
        return {"type": type(value).__name__, "fields": {f.name: encode(getattr(value, f.name)) for f in fields(value)}}
    if isinstance(value, datetime):
        return {"datetime": value.isoformat()}
    if isinstance(value, (tuple, set)):
        return {"collection": type(value).__name__, "items": [encode(x) for x in value]}
    if isinstance(value, list):
        return [encode(x) for x in value]
    if isinstance(value, dict):
        return {"mapping": [[encode(k), encode(v)] for k, v in value.items()]}
    return value


def decode(value):
    if isinstance(value, list):
        return [decode(x) for x in value]
    if not isinstance(value, dict):
        return value
    if "type" in value:
        return _types[value["type"]](**{k: decode(v) for k, v in value["fields"].items()})
    if "datetime" in value:
        return datetime.fromisoformat(value["datetime"])
    if "collection" in value:
        return (tuple if value["collection"] == "tuple" else set)(decode(x) for x in value["items"])
    return {decode(k): decode(v) for k, v in value["mapping"]}


@contextmanager
def session_guard(runtime):
    """同一会话写入串行；多个标签恢复旧快照时拒绝覆盖或继续执行。"""
    with _mutex:
        if getattr(_local, "root", None) == str(runtime.root):
            yield
            return
        path = runtime.root / "session.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+b") as stream:
            stream.seek(0); stream.write(b"0"); stream.flush(); stream.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                raise RuntimeError("此会话正在其他页面运行，请稍后重新打开。") from error
            try:
                snapshot = runtime.root / "session.json"
                disk_revision = json.loads(snapshot.read_text(encoding="utf-8"))["revision"] if snapshot.exists() else 0
                if disk_revision != getattr(runtime, "revision", 0):
                    raise RuntimeError("此会话已在其他页面更新，请重新打开会话后继续。")
                _local.root = str(runtime.root)
                yield
            finally:
                _local.root = None
                stream.seek(0)
                if os.name == "nt":
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def save_session(runtime, deliveries=None):
    try:
        return _save_session(runtime, deliveries)
    except SessionSaveError:
        raise
    except OSError as error:
        raise SessionSaveError("会话保存失败，已暂停推进。请保留当前页面并稍后重试保存。") from error


def _save_session(runtime, deliveries=None):
    with session_guard(runtime):
        workflow = runtime.workflow
        data = {key: getattr(workflow, key) for key in ("conversations", "messages", "runs", "chat_cursor",
            "private_sources", "artifact_scopes", "internal_message_ids", "acceptance", "applications", "application_tasks", "verification_overrides", "web_artifact_checks", "pending_effect", "retry_effect", "retry_spec")}
        revision = getattr(runtime, "revision", 0) + 1
        payload = {"version": 1, "revision": revision, "group_id": runtime.group_id,
                   "names": getattr(runtime, "display_names", {r.agent_id:r.role for r in runtime.pack.roles}),
                   "ids": list(runtime.services.local_tools._workspaces),
                   "deliveries": deliveries if deliveries is not None else getattr(runtime, "deliveries", {}),
                   "state": encode(data)}
        temporary = runtime.root / (".session-" + uuid4().hex)
        try:
            temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            replace_snapshot(temporary, runtime.root / "session.json")
        except OSError as error:
            raise SessionSaveError("会话保存失败，已暂停推进。最新状态仍在当前页面内存中，请勿关闭页面，稍后点击重试保存。") from error
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        runtime.revision = revision
        runtime.deliveries = payload["deliveries"]


def load_session(root):
    from workflow.bootstrap import build_runtime, pack_from_dict, rebind_services
    from local_tools.services import create_services
    root = Path(root)
    payload = json.loads((root / "session.json").read_text(encoding="utf-8"))
    if payload["version"] != 1:
        raise ValueError("不支持的会话版本。")
    pack = pack_from_dict(json.loads((root / "team.json").read_text(encoding="utf-8")))
    runtime = build_runtime(pack, root, persist_team=False)
    services = rebind_services(runtime, payload["ids"])
    runtime.services = services
    workflow = runtime.workflow
    workflow.memory = services.memory
    workflow.tools = {spec.name: (spec, service) for service in (workflow.local, workflow.external) for spec in service.list_tools()}
    for key, value in decode(payload["state"]).items():
        setattr(workflow, key, value)
    runtime.group_id = payload["group_id"]
    runtime.revision = payload["revision"]
    runtime.deliveries = payload["deliveries"]
    runtime.display_names = payload.get("names", {r.agent_id:r.role for r in runtime.pack.roles})
    # 已批准但尚未执行的动作重新询问；中断中动作记unknown，不自动重放。
    for run in workflow.runs.values():
        if run.status in FINISHED_TASKS:
            continue
        for waiting in list(run.approved.values()):
            step = run.steps[waiting.question.subtask_id]
            action = waiting.action
            if action.tool_name == "git_push":
                # C answers are immutable: a new confirmation needs a new action,
                # otherwise a user could not reject a previously approved action.
                from dataclasses import replace
                action = replace(action, action_id=uuid4().hex)
            workflow._wait(run, step, waiting.question.conversation_id,
                "会话重新打开，请重新确认尚未执行的操作：\n" + waiting.question.prompt, action)
        run.approved.clear()
    effect = workflow.pending_effect
    if effect is not None:
        run = workflow.runs[effect.task_id]
        workflow._record(run, effect, contracts.ToolResult(effect.task_id, effect.action_id, "unknown", {},
            error="执行中断，结果尚未确认；先检查已有记录和实际文件，不得盲目重试。"))
        workflow._wait(run, run.steps[effect.subtask_id], run.group_id,
            "上次操作执行中断，结果尚未确认。请先核查已有文件或外部状态，再说明下一步；系统不会自动重做。")
        workflow.pending_effect = None
        workflow.retry_effect = None
        workflow.retry_spec = None
    if workflow.retry_effect is not None and workflow.retry_effect.tool_name == "git_push":
        from dataclasses import replace
        action = replace(workflow.retry_effect, action_id=uuid4().hex)
        run = workflow.runs[action.task_id]
        workflow._wait(run, run.steps[action.subtask_id], run.group_id,
                       "请重新确认尚未执行的发布。", action)
        workflow.retry_effect = workflow.retry_spec = None
    for run in workflow.runs.values():
        if run.status not in FINISHED_TASKS:
            run.status = "waiting_for_user" if run.waiting else "running"
    for task_id, run in workflow.runs.items():
        root_step = run.steps[run.root_id]
        if (run.status not in FINISHED_TASKS and root_step.status in FINISHED_TASKS
                and not run.waiting):
            workflow._finish(task_id, run, root_step.status)
        if run.status in FINISHED_TASKS and task_id not in runtime.deliveries.values():
            message = workflow.send_message(run.group_id, runtime.pack.coordinator_id,
                root_step.summary or run.error or "任务已结束，请查看交付结果。", task_id)
            runtime.deliveries[message.message_id] = task_id
    return runtime


def list_sessions(root):
    result = []
    for path in Path(root).glob("team-*/session.json"):
        try:
            config = json.loads((path.parent / "team.json").read_text(encoding="utf-8"))
            result.append((path.parent, config.get("title", "历史会话"), path.stat().st_mtime))
        except (OSError, ValueError):
            continue
    return sorted(result, key=lambda item: item[2], reverse=True)
