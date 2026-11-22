"""Shared C-side Git request schema and canonical task/manifest helpers."""

from hashlib import sha256
import json
import re

from contracts import ToolSpec
from local_tools.sandbox import path_parts


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def task_key(task_id):
    if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 256 or any(ord(c) < 32 for c in task_id):
        raise ValueError("无效任务标识。")
    # Hash ALL IDs: conditional hashing can alias a Unicode ID with a literal
    # task ID whose value happens to be that Unicode ID's hexadecimal digest.
    return "task-" + sha256(task_id.encode("utf-8")).hexdigest()


def manifest_digest(files):
    return sha256(canonical(files).encode()).hexdigest()


def validate_candidate(value, expected_files=None):
    if (not isinstance(value, dict) or set(value) != {"version", "commit_id", "tree_id", "files", "manifest_sha256"}
            or type(value["version"]) is not int or value["version"] != 1
            or any(not isinstance(value[k], str) or not re.fullmatch("[0-9a-f]{40}", value[k])
                   for k in ("commit_id", "tree_id"))):
        raise ValueError("Git 未返回有效候选 JSON。")
    files = value["files"]
    if not isinstance(files, list) or not 1 <= len(files) <= 120:
        raise ValueError("Git 候选文件数量无效。")
    paths = []
    for entry in files:
        if (not isinstance(entry, dict) or set(entry) != {"path", "sha256", "size"}
                or type(entry["size"]) is not int or entry["size"] < 0
                or not isinstance(entry["sha256"], str) or not re.fullmatch("[0-9a-f]{64}", entry["sha256"])):
            raise ValueError("Git 候选文件清单无效。")
        path_parts(entry["path"])
        paths.append(entry["path"])
    if (paths != sorted(set(paths)) or sum(e["size"] for e in files) > 8 * 1024 * 1024
            or value["manifest_sha256"] != manifest_digest(files)
            or (expected_files is not None and files != expected_files)):
        raise ValueError("Git 候选与所选产物的冻结清单不一致。")
    return value


def push_arguments(candidate, target):
    return {"target": target["remote_url"], "ref": target["ref"],
            "commit_id": candidate["commit_id"], "manifest_sha256": candidate["manifest_sha256"],
            "files": canonical(candidate["files"])}


def git_specs(remote_enabled):
    def spec(name, description, required, optional=(), approval=False):
        return ToolSpec(name, description, {"type": "object",
                        "properties": {k: {"type": "string"} for k in (*required, *optional)},
                        "required": list(required), "additionalProperties": False}, approval)
    result = [spec("git_commit", "提交选定的不可变产物，返回完整候选及 push_arguments；不扫描整个工作目录。path 相对任务 Git 根目录；additional_artifacts 为含 artifact_id/path 的 JSON 数组。",
                   ("artifact_id", "message"), ("path", "additional_artifacts"))]
    if remote_enabled:
        result.extend([
            spec("git_push", "推送已批准的固定候选。逐项复制 git_commit.data.push_arguments，必须由 A 绑定用户批准；unknown 后先 git_status 核查。",
                 ("target", "ref", "commit_id", "manifest_sha256", "files"), approval=True),
            spec("git_status", "只读核查本任务固定提交的远端状态；不会重试推送。使用新的 action_id 获取当前观察。", ("commit_id",)),
        ])
    return tuple(result)
