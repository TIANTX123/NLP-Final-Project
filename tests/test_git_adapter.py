"""C/D request and approval boundaries; fake transport, real storage/locks."""

import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from contracts import HumanReply, ToolRequest, ToolResult
from local_tools import DockerGitRunner, GitRemote, create_services
from local_tools.git_contract import canonical, manifest_digest, task_key
from local_tools.workspace import CommandResult


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.policy = GitRemote("https://example.com/artifacts.git")
        self.runner = DockerGitRunner(remote=self.policy)
        self.restart()
        self.ref = self.ws.write_file("tasks/source/report.md", b"selected old bytes")
        self.calls = []
        self.transport = patch.object(self.runner, "execute", side_effect=self.fake_transport).start()
        self.addCleanup(patch.stopall)

    def restart(self):
        self.services = create_services(self.root, ("writer", "reader"), git_runner=self.runner)
        self.local = self.services.local_tools
        self.ws = self.local.workspace_for("writer")
        self.adapter = self.services.external_tools()

    def fake_transport(self, volume, token, operation, payload, timeout):
        self.calls.append((operation, payload))
        if operation == "init":
            return CommandResult(0, '{"initialized":true}', "", False)
        self.assertIn(operation, ("create", "verify"))
        files = payload["spec"]["files"]
        result = {"version": 1, "commit_id": sha256(canonical(payload).encode()).hexdigest()[:40],
                  "tree_id": "b" * 40, "files": files, "manifest_sha256": manifest_digest(files)}
        return CommandResult(0, canonical(result), "", False)

    def request(self, name, args, action="action-1", **fields):
        return replace(ToolRequest("任务/一", "step-1", action, "writer", name, args), **fields)

    def commit(self, **args):
        request = self.request("git_commit", {"artifact_id": self.ref.artifact_id, "message": "Snapshot", **args})
        result = self.adapter.execute(request, self.ws)
        self.assertEqual(result.status, "succeeded", result)
        return result

    def push_request(self, result=None, action="push-1"):
        return self.request("git_push", (result or self.commit()).data["push_arguments"], action)

    def approve(self, request):
        question = self.adapter.prepare_approval(request, conversation_id="direct-1", recipient_id="user-1")
        reply = HumanReply(question.task_id, question.request_id, question.conversation_id, "user-1", "approve")
        self.assertEqual(self.adapter.record_reply(reply), "approved")
        return question, reply

    def proof(self, request):
        args = request.arguments
        return CommandResult(0, canonical({"version": 1, "remote_url": args["target"], "ref": args["ref"],
                             "expected_oid": args["commit_id"], "observed_oid": args["commit_id"],
                             "verified": True}), "", False)

    def test_specs_replace_legacy_git_and_preserve_delegation(self):
        delegate = Mock()
        specs = self.adapter.list_tools()
        delegate.list_tools.return_value = (*specs, replace(specs[0], name="search"))
        adapter = self.services.external_tools(delegate)
        self.assertEqual([s.name for s in adapter.list_tools()], ["search", "git_commit", "git_push", "git_status"])
        self.assertTrue(next(s for s in adapter.list_tools() if s.name == "git_push").requires_approval)
        request = self.request("search", {"query": "test"})
        expected = ToolResult(request.task_id, request.action_id, "succeeded", {"text": "D"})
        delegate.execute.return_value = expected
        self.assertIs(adapter.execute(request, self.ws), expected)
        delegate.execute.assert_called_once_with(request, self.ws)
        offline = create_services(self.root / "offline", ("writer",), git_runner=DockerGitRunner()).external_tools()
        self.assertEqual([s.name for s in offline.list_tools()], ["git_commit"])
        disabled = create_services(self.root / "disabled", ("writer",)).external_tools(delegate)
        self.assertEqual([s.name for s in disabled.list_tools()], ["search"])

    def test_commit_freezes_selected_artifacts_not_latest_workspace_or_unselected_files(self):
        extra = self.ws.write_file("data/events.csv", b"id,status\n1,cancelled\n")
        self.ws.write_file(self.ref.name, b"new unapproved bytes")
        self.ws.write_file("private.txt", b"must not commit")
        result = self.commit(path="docs/report.md", additional_artifacts=canonical([
            {"artifact_id": extra.artifact_id, "path": "events.csv"}]))
        self.assertEqual([f["path"] for f in result.data["files"]], ["docs/report.md", "events.csv"])
        payload = next(p for operation, p in self.calls if operation == "create")
        self.assertEqual(base64.b64decode(payload["contents"]["docs/report.md"]), b"selected old bytes")
        self.assertEqual(result.data["task_key"], task_key("任务/一"))
        self.assertEqual(self.ws._read_file(self.ref.name), b"new unapproved bytes")
        self.assertNotEqual(task_key("任务/一"), task_key(task_key("任务/一")))

    def test_cross_agent_and_invalid_selection_never_call_backend(self):
        foreign = self.local.workspace_for("reader").write_file("secret.md", b"private")
        for index, args in enumerate((
                {"artifact_id": foreign.artifact_id}, {"path": "../report.md"},
                {"path": "report.py"}, {"path": ".git/report.md"},
                {"additional_artifacts": "null"},
                {"additional_artifacts": canonical([{"artifact_id": self.ref.artifact_id}])})):
            req = self.request("git_commit", {"artifact_id": self.ref.artifact_id, "message": "Snapshot", **args}, str(index))
            self.assertIn(self.adapter.execute(req, self.ws).status, {"denied", "failed"})
        self.assertEqual(self.calls, [])
        req = self.request("git_commit", {"artifact_id": self.ref.artifact_id, "message": "Snapshot"})
        self.assertEqual(self.adapter.execute(req, self.local.workspace_for("reader")).status, "denied")

    def test_action_is_durable_idempotent_and_cannot_change_request(self):
        first = self.commit()
        calls = len(self.calls)
        self.restart()
        self.assertEqual(self.commit(), first)
        self.assertEqual(len(self.calls), calls)
        changed = self.request("git_commit", {"artifact_id": self.ref.artifact_id, "message": "Changed"})
        self.assertEqual(self.adapter.execute(changed, self.ws).status, "denied")

    def test_approval_binds_full_target_content_and_authenticated_user(self):
        request = self.push_request()
        with patch.object(self.ws, "run_command") as run:
            self.assertEqual(self.adapter.execute(request, self.ws).status, "denied")
            self.assertEqual(self.adapter.execute(replace(request, arguments={**request.arguments, "approved": "true"}), self.ws).status, "failed")
            question = self.adapter.prepare_approval(request, conversation_id="direct-1", recipient_id="user-1")
            for key in ("target", "ref", "commit_id", "manifest_sha256"):
                self.assertIn(request.arguments[key], question.prompt)
            self.assertIn("report.md", question.prompt)
            self.assertEqual(question.action_id, request.action_id)
            self.assertEqual(self.adapter.prepare_approval(request, conversation_id="direct-1", recipient_id="user-1"), question)
            good = HumanReply(question.task_id, question.request_id, question.conversation_id, "user-1", "approve")
            for reply in (replace(good, sender_id="other"), replace(good, conversation_id="group"),
                          replace(good, task_id="other"), replace(good, request_id="missing"), replace(good, kind="answer")):
                with self.assertRaises(PermissionError):
                    self.adapter.record_reply(reply)
            run.assert_not_called()
        self.adapter.record_reply(good)
        self.restart()
        with patch.object(self.ws, "run_command", return_value=self.proof(request)) as run:
            self.assertEqual(self.adapter.execute(request, self.ws).status, "succeeded")
            argv = run.call_args.args[0]
            self.assertEqual(argv, ("git", "-C", "tasks/" + task_key(request.task_id), "push", "--porcelain", "origin",
                                   request.arguments["commit_id"] + ":" + request.arguments["ref"]))
            self.assertEqual(self.adapter.record_reply(good), "consumed")
            self.assertEqual(self.adapter.execute(request, self.ws).status, "succeeded")
            run.assert_called_once()
            self.assertEqual(self.adapter.execute(replace(request, action_id="replay"), self.ws).status, "denied")

    def test_approval_cannot_be_reused_for_changed_args_identity_or_policy(self):
        request = self.push_request()
        self.approve(request)
        mutations = [replace(request, arguments={**request.arguments, key: value}) for key, value in (
            ("target", "https://example.com/other.git"), ("ref", "refs/heads/main"), ("commit_id", "f" * 40),
            ("manifest_sha256", "f" * 64), ("files", "[]"))]
        mutations += [replace(request, task_id="other"), replace(request, subtask_id="other"), replace(request, action_id="other")]
        with patch.object(self.ws, "run_command") as run:
            for mutated in mutations:
                self.assertEqual(self.adapter.execute(mutated, self.ws).status, "denied", mutated)
            original = self.runner.remote
            for policy in (replace(original, branch_prefix="other"), replace(original, network="changed")):
                with patch.object(self.runner, "_remote", policy):
                    self.assertEqual(self.adapter.execute(request, self.ws).status, "denied")
            run.assert_not_called()

    def test_reject_cancel_and_duplicate_reply_cannot_grant_or_restore_approval(self):
        result = self.commit()
        for kind in ("reject", "cancel"):
            request = self.push_request(result, kind)
            question = self.adapter.prepare_approval(request, conversation_id="direct-1", recipient_id="user-1")
            reply = HumanReply(question.task_id, question.request_id, question.conversation_id, "user-1", kind)
            self.assertEqual(self.adapter.record_reply(reply), "rejected")
            self.assertEqual(self.adapter.record_reply(reply), "rejected")
            with self.assertRaises(PermissionError):
                self.adapter.record_reply(replace(reply, kind="approve"))
            self.assertEqual(self.adapter.execute(request, self.ws).status, "denied")

    def test_unknown_push_is_not_retried_and_read_only_status_can_confirm(self):
        request = self.push_request()
        self.approve(request)
        with patch.object(self.ws, "run_command", return_value=CommandResult(None, "", "lost ack", False)) as run:
            self.assertEqual(self.adapter.execute(request, self.ws).status, "unknown")
            self.assertEqual(self.adapter.execute(request, self.ws).status, "unknown")
            run.assert_called_once()
        status = self.request("git_status", {"commit_id": request.arguments["commit_id"]}, "check-1")
        output = request.arguments["commit_id"] + "\t" + request.arguments["ref"] + "\n"
        with patch.object(self.ws, "run_command", return_value=CommandResult(0, output, "", False)) as run:
            result = self.adapter.execute(status, self.ws)
            self.assertEqual(result.status, "succeeded")
            self.assertTrue(result.data["confirmed"])
            self.assertEqual(run.call_args.args[0][3:], ("ls-remote", "--exit-code", "origin", request.arguments["ref"]))

    def test_success_requires_exact_remote_confirmation_not_exit_zero(self):
        result = self.commit()
        for index, command in enumerate((CommandResult(0, "Everything up-to-date", "", False),
                                         CommandResult(0, "[]", "", False),
                                         CommandResult(0, '{"verified":true}', "", False),
                                         CommandResult(0, "", "", True))):
            request = self.push_request(result, f"push-{index}")
            self.approve(request)
            with patch.object(self.ws, "run_command", return_value=command):
                self.assertEqual(self.adapter.execute(request, self.ws).status, "unknown")
        status = self.request("git_status", {"commit_id": result.data["commit_id"]}, "check")
        with patch.object(self.ws, "run_command", return_value=CommandResult(0, "f" * 40 + "\tref\n", "", False)):
            self.assertEqual(self.adapter.execute(status, self.ws).status, "failed")

    def test_transport_crash_keeps_consumed_approval_and_pending_operation(self):
        request = self.push_request()
        _, reply = self.approve(request)
        with patch.object(self.ws, "run_command", side_effect=OSError("lost connection")) as run:
            self.assertEqual(self.adapter.execute(request, self.ws).status, "unknown")
            self.assertEqual(self.adapter.execute(request, self.ws).status, "unknown")
            run.assert_called_once()
        self.assertEqual(self.adapter.record_reply(reply), "consumed")
        with self.local._storage.transaction() as db:
            self.assertIsNone(db.execute("SELECT result_json FROM operations WHERE action_id='push-1'").fetchone()[0])

    def test_two_service_instances_cannot_execute_same_approved_action_twice(self):
        request = self.push_request()
        self.approve(request)
        other = self.services.external_tools()
        with patch.object(self.ws, "run_command", return_value=self.proof(request)) as run, ThreadPoolExecutor(2) as pool:
            a = pool.submit(self.adapter.execute, request, self.ws)
            b = pool.submit(other.execute, request, self.ws)
            self.assertEqual(a.result(timeout=5), b.result(timeout=5))
            run.assert_called_once()

    def test_malformed_commit_proof_does_not_register_an_approvable_candidate(self):
        request = self.request("git_commit", {"artifact_id": self.ref.artifact_id, "message": "Snapshot"})
        with patch.object(self.ws._git_service, "commit_artifacts", return_value=CommandResult(0, "{}", "", False)):
            self.assertEqual(self.adapter.execute(request, self.ws).status, "unknown")
        with self.local._storage.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM git_bridge_candidates").fetchone()[0], 0)

    def test_version_five_upgrade_preserves_existing_content_and_operation_history(self):
        request = self.request("create_file", {"path": "keep.txt", "text": "preserved"})
        original = self.local.execute(request)
        self.assertEqual(original.status, "succeeded", original)
        with self.local._storage.transaction() as db:
            db.execute("DROP TABLE git_bridge_candidates")
            db.execute("DROP TABLE git_approvals")
            db.execute("PRAGMA user_version=5")
        self.restart()
        self.assertEqual(self.ws.read_artifact(self.ref.artifact_id), b"selected old bytes")
        self.assertEqual(self.local.execute(request), original)
        with self.local._storage.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 6)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM applications").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM git_approvals").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
