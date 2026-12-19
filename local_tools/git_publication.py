"""One-task publication journal. Unknown network writes are never replayed."""

import json
import re
import time

from local_tools.sandbox import AccessDenied
from local_tools.workspace import CommandResult


def _json(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


class GitPublication:
    """Called only while GitService holds the task lock. Approval belongs to A/D."""

    def __init__(self, storage, runner):
        self.storage = storage
        self.runner = runner

    def execute(self, agent, task, arguments, deadline):
        policy = self.runner.remote
        if policy is None:
            raise AccessDenied("未配置可信 Git 远端，不允许联网操作。")
        target = policy.target_for(agent, task)
        push = arguments[:3] == ("push", "--porcelain", "origin") and len(arguments) == 4
        query = arguments == ("ls-remote", "--exit-code", "origin", target["ref"])
        if push:
            match = re.fullmatch(r"([0-9a-f]{40}):(.+)", arguments[3])
            if match is None or match[2] != target["ref"]:
                raise AccessDenied("推送必须使用已登记完整提交编号和固定任务分支。")
            oid = match[1]
        elif query:
            oid = None
        else:
            raise AccessDenied("不允许修改远端、分支、强制选项或 Git 命令形式。")

        with self.storage.transaction() as db:
            repo = db.execute("SELECT * FROM git_repositories WHERE agent_id=? AND task_key=?", (agent, task)).fetchone()
            publication = db.execute("SELECT * FROM git_publications WHERE agent_id=? AND task_key=?", (agent, task)).fetchone()
            if repo is None or not repo["initialized"]:
                return CommandResult(1, "", "任务尚无已初始化的 Git 仓库。", False)
            if publication is not None and publication["target_json"] != _json(target):
                raise AccessDenied("远端策略与已登记目标不符；不能沿用原发布记录。")
            candidate = None
            if push:
                rows = db.execute("SELECT * FROM git_candidates WHERE agent_id=? AND task_key=?", (agent, task)).fetchall()
                if any(row["result_json"] is None for row in rows):
                    return CommandResult(None, "", "先核查并恢复本地候选，再申请推送。", False)
                candidate = next((row for row in rows if json.loads(row["result_json"])["commit_id"] == oid), None)
                if candidate is None:
                    raise AccessDenied("提交编号不属于此 Agent/任务已完成的候选。")
                if publication is not None and publication["expected_oid"] != oid:
                    raise AccessDenied("任务已绑定其他发布提交；不能替换。")
                attempt = publication is None or publication["state"] == "not_attempted"
                if attempt:
                    # Durable intent precedes all network writes, including a worker
                    # whose successful reply might never reach this process.
                    if publication is None:
                        db.execute("INSERT INTO git_publications VALUES (?,?,?,?,?,'pending',NULL)",
                                   (agent, task, _json(target), candidate["fingerprint"], oid))
                    else:
                        db.execute("UPDATE git_publications SET state='pending' WHERE agent_id=? AND task_key=?", (agent, task))
                    db.execute("UPDATE git_repositories SET current_fingerprint=? WHERE agent_id=? AND task_key=?",
                               (candidate["fingerprint"], agent, task))
                    publication = db.execute("SELECT * FROM git_publications WHERE agent_id=? AND task_key=?", (agent, task)).fetchone()
            else:
                attempt = False

        payload = {"ref": target["ref"]}
        operation = "push" if push and attempt else "remote"
        if operation == "push":
            payload.update(expected_oid=oid, candidate=json.loads(candidate["input_json"]))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return CommandResult(None, "", "Git 远端操作超时；请核查后恢复。", True)
        try:
            result = self.runner.execute(repo["volume"], repo["token"], operation, payload, remaining)
        except OSError:
            return CommandResult(None, "", "Git 远端结果无法确认；只能先查询核查。", False)
        if result.exit_code != 0:
            # A transport failure is not evidence that a branch does not exist or
            # that a previously attempted write did not happen.
            return CommandResult(None, "", "Git 远端核查未取得有效确认。", result.timed_out)
        try:
            response = json.loads(result.stdout)
            observed = response["observed_oid"]
            if (response["remote_url"] != target["remote_url"] or response["ref"] != target["ref"]
                    or (observed is not None and (not isinstance(observed, str)
                        or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", observed)))):
                raise ValueError()
            if operation == "remote":
                if response.get("reachable") is not True:
                    raise ValueError()
            elif (response.get("expected_oid") != oid or response.get("state") not in
                    {"confirmed", "unknown", "not_attempted"} or type(response.get("timed_out")) is not bool
                    or (response["state"] == "confirmed" and observed != oid)):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            return CommandResult(None, "", "Git 远端响应与固定目标不符；未登记成功。", False)

        expected = publication["expected_oid"] if publication is not None else None
        if expected is not None and observed == expected:
            confirmed = {"version": 1, "remote_url": target["remote_url"], "ref": target["ref"],
                         "expected_oid": expected, "observed_oid": observed, "verified": True}
            with self.storage.transaction() as db:
                db.execute("UPDATE git_publications SET state='confirmed',result_json=? WHERE agent_id=? AND task_key=?",
                           (_json(confirmed), agent, task))
            return CommandResult(0, _json(confirmed) if push else f"{observed}\t{target['ref']}\n", "", False)
        if operation == "push" and response["state"] == "not_attempted":
            with self.storage.transaction() as db:
                db.execute("UPDATE git_publications SET state='not_attempted' WHERE agent_id=? AND task_key=?", (agent, task))
            reason = "目标已有其他提交，拒绝覆盖。" if response.get("reason") == "conflict" else "推送前检查失败；未发起远端写入。"
            return CommandResult(1, "", reason, response["timed_out"])
        if publication is not None and publication["state"] == "pending":
            return CommandResult(None, "", "此前推送结果仍不确定；未重试网络写入。", response.get("timed_out", False))
        if publication is not None and publication["state"] == "confirmed":
            return CommandResult(1, "", "远端已偏离此前确认的提交；不会重新推送或覆盖。", False)
        if push:
            return CommandResult(None, "", "推送结果仍不确定；请查询核查。", response.get("timed_out", False))
        return CommandResult(2 if observed is None else 0,
                             "" if observed is None else f"{observed}\t{target['ref']}\n", "", False)
