"""C-owned ExternalTools adapter with durable, exact-action Git approvals.

A authenticates the user and supplies prepare_approval/record_reply calls. Those
methods are trusted assembly capabilities, never model-facing tools. Non-Git D
tools are delegated unchanged; the incompatible legacy Git handlers are not run.
"""

from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import PurePosixPath
import re
import sqlite3
import time
from uuid import uuid4

from contracts import HumanReply, HumanRequest, ToolRequest, ToolResult, ToolSpec
from local_tools._file_lock import resource_lock
from local_tools.git_contract import canonical, git_specs, push_arguments, task_key, validate_candidate
from local_tools.local_service import FileLocalTools, _identifier, _result
from local_tools.sandbox import AccessDenied, path_parts
from local_tools.workspace import WorkspaceAccess


GIT_NAMES = {"git_commit", "git_push", "git_status"}


class GitToolsAdapter:
    def __init__(self, local_tools: FileLocalTools, delegate=None):
        self.local = local_tools
        self.delegate = delegate
        self.storage = local_tools._storage
        self.locks = self.storage.root / "git-adapter-locks"
        self.locks.mkdir(mode=0o700, exist_ok=True)
        if self.locks.is_symlink():
            raise AccessDenied("Git 适配锁目录不能是链接。")

    def _service(self, agent):
        service = self.local.workspace_for(agent)._git_service
        if service is None:
            raise ValueError("未配置 DockerGitRunner。")
        return service

    def list_tools(self) -> tuple[ToolSpec, ...]:
        delegated = tuple(s for s in self.delegate.list_tools() if s.name not in GIT_NAMES) if self.delegate else ()
        workspace = next(iter(self.local._workspaces.values()))
        service = workspace._git_service
        return delegated + (git_specs(service.runner.remote is not None) if service else ())

    def _request(self, request, workspace=None):
        for value in (request.task_id, request.subtask_id, request.action_id, request.agent_id):
            _identifier(value)
        expected = self.local.workspace_for(request.agent_id)
        if workspace is not None and workspace is not expected:
            raise AccessDenied("请求身份与 C 的工作空间不匹配。")
        service = self._service(request.agent_id)
        specs = {s.name: s for s in git_specs(service.runner.remote is not None)}
        if request.tool_name not in specs:
            raise ValueError("Git 工具未启用或缺少可信远端配置。")
        schema, args = specs[request.tool_name].input_schema, request.arguments
        if (not isinstance(args, dict) or not set(schema["required"]) <= set(args) <= set(schema["properties"])
                or any(not isinstance(v, str) or len(v) > 65536 for v in args.values())):
            raise ValueError("Git 参数不符合 ToolSpec；批准必须经可信入口记录。")
        return ToolRequest(request.task_id, request.subtask_id, request.action_id, request.agent_id,
                           request.tool_name, dict(args))

    def _target(self, request):
        policy = self._service(request.agent_id).runner.remote
        return policy.target_for(request.agent_id, task_key(request.task_id)) if policy else None

    def _candidate(self, db, request, check_push=False):
        oid = request.arguments["commit_id"]
        if not re.fullmatch("[0-9a-f]{40}", oid):
            raise ValueError("必须使用完整提交编号。")
        row = db.execute("SELECT * FROM git_bridge_candidates WHERE agent_id=? AND task_id=? AND commit_id=?",
                         (request.agent_id, request.task_id, oid)).fetchone()
        if row is None:
            raise AccessDenied("该候选不属于当前 Agent/任务的已完成提交。")
        candidate = validate_candidate(json.loads(row["candidate_json"]))
        target = self._target(request)
        if target is None or row["target_json"] != canonical(target):
            raise AccessDenied("仓库、分支或远端策略已变化，请重新提交候选并申请批准。")
        if check_push and request.arguments != push_arguments(candidate, target):
            raise AccessDenied("推送参数与冻结候选不一致；须完整复制 push_arguments。")
        return candidate, target

    def prepare_approval(self, request: ToolRequest, *, conversation_id: str, recipient_id: str) -> HumanRequest:
        """A calls before displaying a question; returns the exact HumanRequest."""
        request = self._request(request)
        if request.tool_name != "git_push":
            raise ValueError("仅为 git_push 准备批准问题。")
        _identifier(conversation_id)
        _identifier(recipient_id)
        with self.storage.transaction() as db:
            candidate, target = self._candidate(db, request, True)
            old = db.execute("SELECT * FROM git_approvals WHERE task_id=? AND action_id=?",
                             (request.task_id, request.action_id)).fetchone()
            if old is not None:
                question = HumanRequest(**json.loads(old["question_json"]))
                if (old["request_json"] != canonical(asdict(request)) or old["target_json"] != canonical(target)
                        or question.conversation_id != conversation_id or question.recipient_id != recipient_id):
                    raise AccessDenied("该 action 已绑定不同的批准请求。")
                return question
            if db.execute("SELECT 1 FROM operations WHERE task_id=? AND action_id=?",
                          (request.task_id, request.action_id)).fetchone():
                raise AccessDenied("该 action 已执行或被拒绝；新批准须使用新的 action_id。")
            detail = {"task_id": request.task_id, "agent_id": request.agent_id, "action_id": request.action_id,
                      "remote_url": target["remote_url"], "ref": target["ref"],
                      "commit_id": candidate["commit_id"], "manifest_sha256": candidate["manifest_sha256"],
                      "files": candidate["files"], "policy_sha256": sha256(canonical(target).encode()).hexdigest()}
            prompt = ("是否批准将以下固定产物快照发布到指定任务分支？这是无父提交的独立根快照，不会合并或覆盖已有分支。\n"
                      + json.dumps(detail, ensure_ascii=False, sort_keys=True, indent=2))
            question = HumanRequest(request.task_id, request.subtask_id, uuid4().hex, conversation_id,
                                    recipient_id, "approval", prompt, request.action_id)
            db.execute("INSERT INTO git_approvals VALUES (?,?,?,?,?,?,NULL,'pending')",
                       (request.task_id, request.action_id, question.request_id, canonical(asdict(request)),
                        canonical(asdict(question)), canonical(target)))
            return question

    def record_reply(self, reply: HumanReply) -> str:
        """A calls only after authenticating the real user and active conversation."""
        with self.storage.transaction() as db:
            row = db.execute("SELECT * FROM git_approvals WHERE request_id=? AND task_id=?",
                             (reply.request_id, reply.task_id)).fetchone()
            if row is None:
                raise AccessDenied("批准问题不存在。")
            question = HumanRequest(**json.loads(row["question_json"]))
            if (reply.sender_id != question.recipient_id or reply.conversation_id != question.conversation_id
                    or reply.kind not in {"approve", "reject", "cancel"}):
                raise AccessDenied("答复人与会话或答复类型不匹配。")
            encoded = canonical(asdict(reply))
            if row["reply_json"] is not None:
                if row["reply_json"] != encoded:
                    raise AccessDenied("此批准问题已回答，不能改写答复。")
                return row["state"]
            state = "approved" if reply.kind == "approve" else "rejected"
            db.execute("UPDATE git_approvals SET reply_json=?,state=? WHERE request_id=?",
                       (encoded, state, reply.request_id))
            return state

    @staticmethod
    def _failure(request, status, message):
        return ToolResult(request.task_id, request.action_id, status, {}, error=message)

    def execute(self, request: ToolRequest, workspace: WorkspaceAccess) -> ToolResult:
        try:
            if request.tool_name not in GIT_NAMES:
                if workspace is not self.local.workspace_for(request.agent_id):
                    return self._failure(request, "denied", "请求身份与工作空间不匹配。")
                if self.delegate is None:
                    return self._failure(request, "failed", "未知外部工具。")
                return self.delegate.execute(request, workspace)
            request = self._request(request, workspace)
            lock_name = sha256(canonical([request.agent_id, request.task_id]).encode()).hexdigest() + ".lock"
            with resource_lock(self.locks, lock_name, time.monotonic() + 65):
                return self._execute(request, workspace)
        except PermissionError as error:
            return self._failure(request, "denied", str(error))
        except (ValueError, KeyError, FileNotFoundError, FileExistsError) as error:
            return self._failure(request, "failed", str(error))
        except (OSError, sqlite3.Error):
            return self._failure(request, "unknown", "Git 操作未确认；不要盲目重试推送，使用新 action_id 调用 git_status 核查。")

    def _execute(self, request, workspace):
        encoded = canonical(asdict(request))
        with self.storage.transaction() as db:
            old = db.execute("SELECT * FROM operations WHERE task_id=? AND action_id=?",
                             (request.task_id, request.action_id)).fetchone()
            if old is not None:
                if old["request_json"] != encoded:
                    raise AccessDenied("action_id 已绑定其他请求，不能改写参数或身份。")
                return (_result(old["result_json"]) if old["result_json"] else
                        self._failure(request, "unknown", "原操作结果未确认；推送只可先用 git_status 核查。"))
            if request.tool_name == "git_push":
                _, target = self._candidate(db, request, True)
                approval = db.execute("SELECT * FROM git_approvals WHERE task_id=? AND action_id=?",
                                      (request.task_id, request.action_id)).fetchone()
                if (approval is None or approval["state"] != "approved" or approval["request_json"] != encoded
                        or approval["target_json"] != canonical(target)):
                    raise AccessDenied("缺少与本次固定请求匹配的用户批准。")
                db.execute("UPDATE git_approvals SET state='consumed' WHERE task_id=? AND action_id=?",
                           (request.task_id, request.action_id))
            db.execute("INSERT INTO operations VALUES (?,?,?,NULL)", (request.task_id, request.action_id, encoded))
        try:
            result = self._commit(request, workspace) if request.tool_name == "git_commit" else self._remote(request, workspace)
        except PermissionError as error:
            result = self._failure(request, "denied", str(error))
        except (ValueError, KeyError, FileNotFoundError, FileExistsError) as error:
            result = self._failure(request, "failed", str(error))
        with self.storage.transaction() as db:
            db.execute("UPDATE operations SET result_json=? WHERE task_id=? AND action_id=?",
                       (canonical(asdict(result)), request.task_id, request.action_id))
        return result

    def _commit(self, request, workspace):
        args = request.arguments
        extras = json.loads(args.get("additional_artifacts", "[]"))
        if not isinstance(extras, list) or len(extras) > 119:
            raise ValueError("additional_artifacts 必须是不超过 119 项的 JSON 数组。")
        selection, expected = {}, []
        for item in [{"artifact_id": args["artifact_id"], **({"path": args["path"]} if "path" in args else {})}, *extras]:
            if (not isinstance(item, dict) or not {"artifact_id"} <= set(item) <= {"artifact_id", "path"}
                    or any(not isinstance(v, str) for v in item.values())):
                raise ValueError("每个提交条目必须含 artifact_id，可选 path。")
            content = workspace.read_artifact(item["artifact_id"])
            with self.storage.transaction() as db:
                ref, _, _ = self.storage.artifact(db, item["artifact_id"])
            path = item.get("path", PurePosixPath(ref.name).name)
            path_parts(path)
            if path in selection or PurePosixPath(path).suffix != PurePosixPath(ref.name).suffix:
                raise ValueError("提交文件路径不能重复或改变原产物扩展名。")
            selection[path] = item["artifact_id"]
            expected.append({"path": path, "sha256": sha256(content).hexdigest(), "size": len(content)})
        expected.sort(key=lambda row: row["path"])
        service = self._service(request.agent_id)
        command = service.commit_artifacts(workspace, task_key(request.task_id), selection, args["message"],
                                           min(30, service.runner.max_timeout_seconds))
        if command.exit_code is None or command.timed_out:
            return self._failure(request, "unknown", command.stderr or "Git 提交结果未确认。")
        if command.exit_code != 0:
            return self._failure(request, "failed", command.stderr or "Git 提交失败。")
        try:
            candidate = validate_candidate(json.loads(command.stdout), expected)
        except (ValueError, TypeError):
            return self._failure(request, "unknown", "Git 提交响应与不可变产物清单不符，未登记可批准候选。")
        target = self._target(request)
        with self.storage.transaction() as db:
            db.execute("INSERT INTO git_bridge_candidates VALUES (?,?,?,?,?) ON CONFLICT(agent_id,task_id,commit_id) "
                       "DO UPDATE SET candidate_json=excluded.candidate_json,target_json=excluded.target_json",
                       (request.agent_id, request.task_id, candidate["commit_id"], canonical(candidate),
                        canonical(target) if target else None))
        data = {**candidate, "task_key": task_key(request.task_id),
                "push_arguments": push_arguments(candidate, target) if target else None}
        return ToolResult(request.task_id, request.action_id, "succeeded", data)

    def _remote(self, request, workspace):
        with self.storage.transaction() as db:
            candidate, target = self._candidate(db, request, request.tool_name == "git_push")
        prefix = ("git", "-C", "tasks/" + task_key(request.task_id))
        pushing = request.tool_name == "git_push"
        arguments = (("push", "--porcelain", "origin", candidate["commit_id"] + ":" + target["ref"])
                     if pushing else ("ls-remote", "--exit-code", "origin", target["ref"]))
        command = workspace.run_command(prefix + arguments, min(60, self._service(request.agent_id).runner.max_timeout_seconds))
        if command.exit_code is None or command.timed_out:
            return self._failure(request, "unknown", command.stderr or "远端结果未确认；请只读核查。")
        if command.exit_code != 0:
            return self._failure(request, "failed", command.stderr or "远端未确认指定提交。")
        if pushing:
            try:
                proof = json.loads(command.stdout)
                if (type(proof.get("version")) is not int or proof["version"] != 1
                        or proof.get("remote_url") != target["remote_url"] or proof.get("ref") != target["ref"]
                        or proof.get("expected_oid") != candidate["commit_id"]
                        or proof.get("observed_oid") != candidate["commit_id"] or proof.get("verified") is not True):
                    raise ValueError()
            except (ValueError, TypeError, AttributeError):
                return self._failure(request, "unknown", "推送响应缺少与固定目标匹配的远端确认。")
        else:
            if command.stdout != f"{candidate['commit_id']}\t{target['ref']}\n":
                return self._failure(request, "failed", "远端引用未指向所选提交，不会自动重新推送。")
        data = {"version": 1, "remote_url": target["remote_url"], "ref": target["ref"],
                "commit_id": candidate["commit_id"], "manifest_sha256": candidate["manifest_sha256"],
                "files": candidate["files"], "verified": True, "confirmed": True}
        return ToolResult(request.task_id, request.action_id, "succeeded", data)
