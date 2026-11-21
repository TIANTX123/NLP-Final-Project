"""Task snapshots and restricted publication behind the agent-bound interface."""

import base64
from contextlib import contextmanager
from hashlib import sha256
import json
import os
import re
import sqlite3
import stat
import time
from uuid import uuid4

from local_tools.git_runner import DockerGitRunner
from local_tools.git_publication import GitPublication
from local_tools.sandbox import AccessDenied, path_parts
from local_tools.storage import Storage
from local_tools.workspace import CommandResult


def _json(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


class GitService:
    """Trusted assembly only. A/D still authenticate task and approval context."""

    def __init__(self, storage: Storage, runner: DockerGitRunner, *,
                 author_name="NLP C Agent", author_email="nlp-c@localhost"):
        if (not isinstance(author_name, str) or not 1 <= len(author_name) <= 128
                or author_name != author_name.strip()
                or any(ord(c) < 32 or ord(c) == 127 or c in "<>" for c in author_name)):
            raise ValueError("无效的 Git 作者名称。")
        if (not isinstance(author_email, str) or len(author_email) > 128
                or not re.fullmatch(r"[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+", author_email)):
            raise ValueError("无效的 Git 作者邮箱。")
        self.storage = storage
        self.runner = runner
        self.author_name = author_name
        self.author_email = author_email
        self._locks = storage.root / "git-locks"
        self._locks.mkdir(mode=0o700, exist_ok=True)
        if self._locks.is_symlink():
            raise AccessDenied("Git 锁目录不能是链接。")

    @contextmanager
    def _lock(self, agent, task, deadline):
        name = sha256(_json([agent, task]).encode()).hexdigest() + ".lock"
        if os.name == "nt":
            from local_tools._windows_files import task_lock
            with task_lock(self._locks, name, deadline):
                yield
            return
        import fcntl
        directory = os.open(self._locks, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
            # Separate atomic creation from opening an existing file. On macOS,
            # concurrent O_CREAT|O_NOFOLLOW opens can spuriously return ENOENT.
            try:
                fd = os.open(name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
            except FileExistsError:
                fd = os.open(name, flags, dir_fd=directory)
        finally:
            os.close(directory)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise AccessDenied("Git 锁文件不是私有普通文件。")
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("等待任务 Git 锁超时。")
                    time.sleep(min(.05, max(0, deadline - time.monotonic())))
            yield
        finally:
            os.close(fd)

    @staticmethod
    def _parse(argv):
        if (len(argv) < 4 or argv[:2] != ("git", "-C")
                or not re.fullmatch(r"tasks/[A-Za-z0-9][A-Za-z0-9_-]{0,127}", argv[2])):
            raise AccessDenied("Git 必须使用规范的 tasks/<task_key> 目录。")
        task = argv[2].split("/")[1]
        if argv[3:] == ("rev-parse", "--verify", "HEAD"):
            return task, None, ()
        if (len(argv) < 8 or argv[3:5] != ("commit", "-m") or argv[6] != "--"):
            raise AccessDenied("仅开放离线 commit 和 rev-parse；不允许远端或任意 Git 命令。")
        message = argv[5]
        if (not message.strip() or len(message.encode("utf-8")) > 4096
                or any(ord(c) < 32 or ord(c) == 127 for c in message)):
            raise ValueError("提交信息必须是非空、无控制字符的单行 UTF-8 文本，最多 4096 字节。")
        paths = tuple(sorted(argv[7:]))
        if not 1 <= len(paths) <= 120 or len(set(paths)) != len(paths):
            raise ValueError("明确选择 1–120 个不重复文件。")
        for path in paths:
            parts = path_parts(path)
            if (".git" in parts or any(ord(c) == 127 for c in path)
                    or len(path.encode("utf-8")) > 1024):
                raise AccessDenied("Git 文件路径不符合限制。")
            if any(other.startswith(path + "/") for other in paths):
                raise ValueError("Git 文件路径不能同时是其他文件的目录。")
        return task, message, paths

    def execute(self, workspace, argv, timeout):
        self.runner.validate_timeout(timeout)
        remote = len(argv) > 3 and argv[3] in {"push", "ls-remote"}
        task, message, paths = self._parse(argv[:3] + ("rev-parse", "--verify", "HEAD") if remote else argv)
        deadline = time.monotonic() + timeout
        try:
            with self._lock(workspace.agent_id, task, deadline):
                if remote:
                    return GitPublication(self.storage, self.runner).execute(workspace.agent_id, task, argv[3:], deadline)
                return self._execute_locked(workspace, task, message, paths, deadline)
        except TimeoutError:
            return CommandResult(None, "", "Git 操作超时；请核查候选状态。", True)
        except sqlite3.Error:
            return CommandResult(None, "", "Git 持久化状态不可用；请核查后恢复。", False)

    def commit_artifacts(self, workspace, task, selection, message, timeout):
        """Trusted C adapter entry: freeze owned immutable bytes in the Git lock.

        No mutable staging directory and no change to WorkspaceAccess's Protocol.
        The model cannot call this method or supply a different workspace identity.
        """
        self.runner.validate_timeout(timeout)
        task, message, paths = self._parse(("git", "-C", "tasks/" + task, "commit", "-m", message,
                                           "--", *selection))
        deadline = time.monotonic() + timeout
        try:
            with self._lock(workspace.agent_id, task, deadline):
                return self._execute_locked(workspace, task, message, paths, deadline, selection)
        except TimeoutError:
            return CommandResult(None, "", "Git 候选冻结/执行超时，请核查后恢复。", True)
        except sqlite3.Error:
            return CommandResult(None, "", "Git 候选冻结/执行结果未确认，请核查后恢复。", False)

    def _execute_locked(self, workspace, task, message, paths, deadline, source_artifacts=None):
        agent = workspace.agent_id
        with self.storage.transaction() as db:
            repo = db.execute("SELECT * FROM git_repositories WHERE agent_id=? AND task_key=?",
                              (agent, task)).fetchone()
            pending = db.execute("SELECT * FROM git_candidates WHERE agent_id=? AND task_key=? "
                                 "AND result_json IS NULL", (agent, task)).fetchone()
            if message is not None:
                # Holding the normal storage transaction prevents C file writes while freezing.
                files = {}
                total = 0
                for path in paths:
                    if source_artifacts is None:
                        content = workspace._read_file(f"tasks/{task}/{path}")
                    else:
                        ref, content, _ = self.storage.artifact(db, source_artifacts[path])
                        if ref.owner_agent_id != workspace.agent_id:
                            raise AccessDenied("Git 只能提交当前 Agent 拥有的产物。")
                        workspace._validate_content(content)
                    total += len(content)
                    if total > 8 * 1024 * 1024:
                        raise ValueError("Git 候选文件总量超过 8 MiB。")
                    files[path] = content
                manifest = [{"path": path, "size": len(data), "sha256": sha256(data).hexdigest()}
                            for path, data in files.items()]
                spec = {"files": manifest, "message": message, "author_name": self.author_name,
                        "author_email": self.author_email}
                fingerprint = sha256(_json(spec).encode()).hexdigest()
                publication = db.execute("SELECT * FROM git_publications WHERE agent_id=? AND task_key=?", (agent, task)).fetchone()
                if publication is not None and publication["candidate_fingerprint"] != fingerprint:
                    raise AccessDenied("任务已绑定发布候选；不能在发布过程中替换内容。")
                if pending is not None and pending["fingerprint"] != fingerprint:
                    return CommandResult(None, "", "存在待恢复的冻结候选；先调用 rev-parse 核查恢复。", False)
                if repo is None:
                    db.execute("INSERT INTO git_repositories(agent_id,task_key,volume,token) VALUES (?,?,?,?)",
                               (agent, task, "nlp-c-git-" + uuid4().hex, uuid4().hex))
                    repo = db.execute("SELECT * FROM git_repositories WHERE agent_id=? AND task_key=?",
                                      (agent, task)).fetchone()
                candidate = db.execute("SELECT * FROM git_candidates WHERE agent_id=? AND task_key=? "
                                       "AND fingerprint=?", (agent, task, fingerprint)).fetchone()
                if candidate is None:
                    count = db.execute("SELECT COUNT(*) FROM git_candidates WHERE agent_id=? AND task_key=?",
                                       (agent, task)).fetchone()[0]
                    if count >= 32:
                        raise ValueError("每个任务最多保留 32 个候选版本。")
                    payload = {"spec": spec, "fingerprint": fingerprint, "timestamp": int(time.time()),
                               "contents": {p: base64.b64encode(c).decode("ascii") for p, c in files.items()}}
                    db.execute("INSERT INTO git_candidates VALUES (?,?,?,?,NULL)",
                               (agent, task, fingerprint, _json(payload)))
                    candidate = db.execute("SELECT * FROM git_candidates WHERE agent_id=? AND task_key=? "
                                           "AND fingerprint=?", (agent, task, fingerprint)).fetchone()
            else:
                if repo is None:
                    return CommandResult(1, "", "此任务尚无 Git 候选。", False)
                candidate = pending or db.execute(
                    "SELECT * FROM git_candidates WHERE agent_id=? AND task_key=? AND fingerprint=?",
                    (agent, task, repo["current_fingerprint"])).fetchone()
                if candidate is None:
                    return CommandResult(1, "", "此任务尚无 Git 候选。", False)

        def run(operation, payload):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return CommandResult(None, "", "Git 执行超时；冻结候选已保留。", True)
            try:
                return self.runner.execute(repo["volume"], repo["token"], operation, payload, remaining)
            except OSError:
                # An intent is durable now. Even a cleanup or daemon failure must not lose it.
                return CommandResult(None, "", "Git 执行状态无法确认；请核查 Docker 与冻结候选。", False)

        if not repo["initialized"]:
            initialized = run("init", {})
            if initialized.exit_code != 0:
                return initialized
            try:
                if json.loads(initialized.stdout) != {"initialized": True}:
                    raise ValueError("unexpected init result")
            except (TypeError, ValueError):
                return CommandResult(None, "", "Git 初始化未返回有效确认。", False)
            with self.storage.transaction() as db:
                db.execute("UPDATE git_repositories SET initialized=1 WHERE agent_id=? AND task_key=?",
                           (agent, task))

        payload = json.loads(candidate["input_json"])
        # Offline recovery uses ONLY the frozen input and its original timestamp.
        # A completed candidate is verified, never silently rebuilt after corruption.
        operation = "create" if candidate["result_json"] is None else "verify"
        result = run(operation, payload)
        if result.exit_code != 0:
            return result
        try:
            response = json.loads(result.stdout)
            expected = {"version": 1, "files": payload["spec"]["files"],
                        "manifest_sha256": sha256(_json(payload["spec"]["files"]).encode()).hexdigest()}
            if (set(response) != {*expected, "commit_id", "tree_id"}
                    or any(response[k] != v for k, v in expected.items())
                    or any(not isinstance(response[k], str) or not re.fullmatch("[0-9a-f]{40}", response[k])
                           for k in ("commit_id", "tree_id"))):
                raise ValueError("invalid candidate response")
            if candidate["result_json"] is not None and json.loads(candidate["result_json"]) != response:
                raise ValueError("persisted candidate mismatch")
        except (KeyError, TypeError, ValueError):
            return CommandResult(None, "", "Git 结果与冻结清单不符，未登记成功。", False)
        encoded = _json(response)
        with self.storage.transaction() as db:
            db.execute("UPDATE git_candidates SET result_json=? WHERE agent_id=? AND task_key=? AND fingerprint=?",
                       (encoded, agent, task, candidate["fingerprint"]))
            db.execute("UPDATE git_repositories SET current_fingerprint=? WHERE agent_id=? AND task_key=?",
                       (candidate["fingerprint"], agent, task))
        return CommandResult(0, (response["commit_id"] + "\n") if message is None else encoded, "", False)
