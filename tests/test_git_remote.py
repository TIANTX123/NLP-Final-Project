"""Real authenticated HTTPS Git tests confined to a temporary internal Docker network."""

from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from local_tools import DockerGitRunner, FileLocalTools, GitCredentials, GitRemote
from local_tools.sandbox import AccessDenied
from local_tools.workspace import CommandResult
from git_https_fixture import HTTPSGitFixture


class ApprovedGitAdapter:
    """Test-only D adapter, with real Git. Formal D implementation remains D's work."""

    def __init__(self, policy):
        self.policy = policy
        self.candidates = {}
        self.pushes = []

    def list_tools(self):
        from demo.services import tool
        return (tool("git_commit", "测试接入：真实任务提交", "artifact_id"),
                tool("git_push", "测试接入：真实受限推送", "remote_url", "ref", "commit_id",
                     "manifest_sha256", "files", approval=True))

    def execute(self, request, workspace):
        from contracts import ToolResult
        args = request.arguments
        key = request.agent_id, request.task_id
        target = self.policy.target_for(*key)
        if request.tool_name == "git_commit":
            content = workspace.read_artifact(args["artifact_id"])
            artifact = workspace.write_file(f"tasks/{request.task_id}/clean.py", content)
            command = workspace.run_command(("git", "-C", f"tasks/{request.task_id}", "commit", "-m",
                                             "Validated script", "--", "clean.py"), 20)
            if command.exit_code == 0:
                data = json.loads(command.stdout)
                if data["files"][0]["sha256"] != sha256(content).hexdigest():
                    raise ValueError("Committed bytes differ from selected artifact")
                data.update(remote_url=target["remote_url"], ref=target["ref"])
                self.candidates[key] = data
                return ToolResult(request.task_id, request.action_id, "succeeded", data, (artifact,))
        else:
            expected = self.candidates[key]
            frozen = {field: expected[field] for field in ("remote_url", "ref", "commit_id", "manifest_sha256")}
            frozen["files"] = json.dumps(expected["files"], sort_keys=True)
            if (args != frozen or args["remote_url"] != target["remote_url"] or args["ref"] != target["ref"]):
                return ToolResult(request.task_id, request.action_id, "denied", {}, error="Approved target changed")
            self.pushes.append(request)
            command = workspace.run_command(("git", "-C", f"tasks/{request.task_id}", "push", "--porcelain",
                                             "origin", args["commit_id"] + ":" + args["ref"]), 20)
            if command.exit_code == 0:
                return ToolResult(request.task_id, request.action_id, "succeeded", json.loads(command.stdout))
        return ToolResult(request.task_id, request.action_id, "unknown" if command.exit_code is None else "failed",
                          {}, error=command.stderr)


class RemotePolicyTests(unittest.TestCase):
    def test_only_canonical_https_targets_and_safe_networks_are_accepted(self):
        for url in ("http://example.com/r.git", "file:///repo.git", "ssh://example.com/r.git",
                    "https://u:secret@example.com/r.git", "https://example.com/r.git?x=1",
                    "https://example.com/r.git#x", "https://example.com/../r.git", "https://example.com:443/r.git",
                    "https://example.com/%2e%2e/r.git", "https://EXAMPLE.com/r.git"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                GitRemote(url)
        for prefix in ("../main", "heads/*", "-bad", "main.lock", "a//b"):
            with self.assertRaises(ValueError):
                GitRemote("https://example.com/r.git", branch_prefix=prefix)
        for network in ("host", "container:other", "--privileged"):
            with self.assertRaises(ValueError):
                GitRemote("https://example.com/r.git", network=network)
        policy = GitRemote("https://example.com/r.git")
        self.assertNotEqual(policy.target_for("a", "t")["ref"], policy.target_for("b", "t")["ref"])

    def test_credentials_do_not_appear_in_repr_or_provider_errors(self):
        secret = "DO-NOT-PRINT-THIS"
        self.assertNotIn(secret, repr(GitCredentials("tester", secret)))
        def unavailable(url):
            raise RuntimeError(secret)
        with self.assertRaises(OSError) as found:
            GitRemote("https://example.com/r.git", credential_provider=unavailable).worker_config()
        self.assertNotIn(secret, str(found.exception))


@unittest.skipUnless(os.environ.get("NLP_C_GIT_TESTS") == "1", "opt-in real Git HTTPS tests")
class RemoteIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.image = DockerGitRunner()._runtime._resolve_image()
        cls.fixture = HTTPSGitFixture(cls.image).start()

    @classmethod
    def tearDownClass(cls):
        cls.fixture.stop()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "runtime"
        self.repository = self.fixture.new_repository()
        self.policy = self.fixture.policy(self.repository)
        self.runner = DockerGitRunner(remote=self.policy)
        self.local = FileLocalTools(self.root, ("writer", "researcher"), git_runner=self.runner)
        self.ws = self.local.workspace_for("writer")
        self.ws.write_file("tasks/task-1/report.md", b"approved bytes\n")
        self.addCleanup(self.remove_volumes)
        self.candidate = self.commit()
        self.target = self.policy.target_for("writer", "task-1")

    def remove_volumes(self):
        with self.local._storage.transaction() as db:
            volumes = [row[0] for row in db.execute("SELECT volume FROM git_repositories")]
        for volume in volumes:
            self.fixture.docker("volume", "rm", volume)

    def commit(self, message="Selected snapshot"):
        result = self.ws.run_command(("git", "-C", "tasks/task-1", "commit", "-m", message, "--", "report.md"), 20)
        self.assertEqual(result.exit_code, 0, result)
        return json.loads(result.stdout)

    def push(self, oid=None, workspace=None, timeout=20):
        return (workspace or self.ws).run_command(("git", "-C", "tasks/task-1", "push", "--porcelain", "origin",
                                    (oid or self.candidate["commit_id"]) + ":" + self.target["ref"]), timeout)

    def query(self, workspace=None):
        return (workspace or self.ws).run_command(("git", "-C", "tasks/task-1", "ls-remote", "--exit-code", "origin",
                                    self.target["ref"]), 20)

    def test_real_https_push_contains_fixed_commit_and_duplicate_is_read_only(self):
        self.assertEqual(self.query().exit_code, 2)
        self.ws.write_file("tasks/task-1/report.md", b"newer unapproved bytes")
        newer = self.commit("Newer unapproved candidate")
        self.assertNotEqual(newer["commit_id"], self.candidate["commit_id"])
        result = self.push()
        self.assertEqual(result.exit_code, 0, result)
        proof = json.loads(result.stdout)
        self.assertTrue(proof["verified"])
        self.assertEqual(proof["expected_oid"], self.candidate["commit_id"])
        self.assertEqual(self.fixture.git(self.repository, "show", self.target["ref"] + ":report.md"), "approved bytes\n")
        self.assertEqual(self.fixture.pushes(self.repository), 1)
        self.assertEqual(self.push().exit_code, 0)
        self.assertEqual(self.query().exit_code, 0)
        self.assertEqual(self.fixture.pushes(self.repository), 1)
        with self.assertRaises(AccessDenied):
            self.push(newer["commit_id"])
        with self.assertRaises(AccessDenied):
            self.commit("replace published task")

    def test_lost_response_reconciles_after_restart_without_repush(self):
        self.fixture.fault(self.repository, lose_ack=True, block_verify=True)
        result = self.push()
        self.assertIsNone(result.exit_code, result)
        self.assertEqual(self.fixture.pushes(self.repository), 1)
        self.fixture.fault(self.repository)
        restarted = FileLocalTools(self.root, ("writer",), git_runner=DockerGitRunner(remote=self.policy)).workspace_for("writer")
        result = self.push(workspace=restarted)
        self.assertEqual(result.exit_code, 0, result)
        self.assertEqual(self.fixture.pushes(self.repository), 1)

    def test_absent_remote_after_attempt_stays_unknown_and_is_not_retried(self):
        self.fixture.fault(self.repository, reject_push=True)
        first = self.push()
        self.assertIsNone(first.exit_code, first)
        self.fixture.fault(self.repository)
        self.assertIsNone(self.query().exit_code)
        self.assertIsNone(self.push().exit_code)
        self.assertEqual(self.fixture.pushes(self.repository), 1)

    def test_wrong_branch_foreign_commit_and_force_are_rejected_before_network(self):
        commands = [
            ("push", "--force", "origin", self.candidate["commit_id"] + ":" + self.target["ref"]),
            ("push", "--porcelain", "origin", "HEAD:" + self.target["ref"]),
            ("push", "--porcelain", "origin", "a" * 40 + ":" + self.target["ref"]),
            ("push", "--porcelain", "origin", self.candidate["commit_id"] + ":refs/heads/main"),
            ("ls-remote", "--exit-code", "https://other.invalid/r.git", self.target["ref"]),
        ]
        with patch.object(self.runner, "execute") as run:
            for command in commands:
                with self.subTest(command=command), self.assertRaises(AccessDenied):
                    self.ws.run_command(("git", "-C", "tasks/task-1", *command), 20)
            run.assert_not_called()
        self.assertEqual(self.fixture.pushes(self.repository), 0)

    def test_target_change_after_intent_is_denied(self):
        self.assertEqual(self.push().exit_code, 0)
        for changed in (replace(self.policy, branch_prefix="changed"),
                        replace(self.policy, url="https://example.invalid/replacement.git")):
            workspace = FileLocalTools(self.root, ("writer",), git_runner=DockerGitRunner(remote=changed)).workspace_for("writer")
            target = changed.target_for("writer", "task-1")
            with self.assertRaises(AccessDenied):
                workspace.run_command(("git", "-C", "tasks/task-1", "ls-remote", "--exit-code", "origin", target["ref"]), 20)
        self.assertEqual(self.fixture.pushes(self.repository), 1)

    def test_existing_and_racing_foreign_commits_are_never_overwritten(self):
        tree = self.fixture.git(self.repository, "mktree").strip()
        foreign = self.fixture.git(self.repository, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                   "commit-tree", tree, "-m", "Foreign root").strip()
        self.fixture.git(self.repository, "update-ref", self.target["ref"], foreign)
        result = self.push()
        self.assertEqual(result.exit_code, 1, result)
        self.assertEqual(self.fixture.pushes(self.repository), 0)
        self.fixture.git(self.repository, "update-ref", "-d", self.target["ref"])
        self.fixture.fault(self.repository, race_ref=self.target["ref"], race_oid=foreign)
        result = self.push()
        self.assertIsNone(result.exit_code, result)
        self.assertEqual(self.fixture.git(self.repository, "rev-parse", self.target["ref"]).strip(), foreign)
        self.assertEqual(self.fixture.pushes(self.repository), 0)

    def test_real_network_timeout_after_commit_is_reconciled_without_repush(self):
        self.fixture.fault(self.repository, slow_ack=5)
        result = self.push(timeout=2)
        self.assertIsNone(result.exit_code, result)
        self.assertTrue(result.timed_out, result)
        self.assertEqual(self.fixture.pushes(self.repository), 1)
        self.fixture.fault(self.repository)
        self.assertEqual(self.query().exit_code, 0)
        self.assertEqual(self.push().exit_code, 0)
        self.assertEqual(self.fixture.pushes(self.repository), 1)

    def test_wrong_credentials_fail_before_write_then_rotation_allows_explicit_retry(self):
        provider = lambda url: GitCredentials("tester", "wrong-test-token")
        wrong = replace(self.policy, credential_provider=provider)
        ws = FileLocalTools(self.root, ("writer",), git_runner=DockerGitRunner(remote=wrong)).workspace_for("writer")
        result = self.push(workspace=ws)
        self.assertEqual(result.exit_code, 1, result)
        self.assertEqual(self.fixture.pushes(self.repository), 0)
        # Only a verified pre-write failure permits another explicit push call.
        self.assertEqual(self.push().exit_code, 0)
        self.assertEqual(self.fixture.pushes(self.repository), 1)

    def test_remote_drift_after_success_does_not_trigger_republication(self):
        self.assertEqual(self.push().exit_code, 0)
        self.fixture.git(self.repository, "update-ref", "-d", self.target["ref"])
        self.assertEqual(self.push().exit_code, 1)
        self.assertEqual(self.fixture.pushes(self.repository), 1)

    def test_host_loses_success_ack_but_restart_reads_actual_remote(self):
        original = self.runner.execute
        def lost(*args):
            result = original(*args)
            if args[2] == "push":
                self.assertEqual(json.loads(result.stdout)["state"], "confirmed")
                return CommandResult(None, "", "test lost host acknowledgement", False)
            return result
        with patch.object(self.runner, "execute", side_effect=lost):
            self.assertIsNone(self.push().exit_code)
        restarted = FileLocalTools(self.root, ("writer",), git_runner=DockerGitRunner(remote=self.policy)).workspace_for("writer")
        self.assertEqual(self.push(workspace=restarted).exit_code, 0)
        self.assertEqual(self.fixture.pushes(self.repository), 1)

    def test_other_agent_cannot_publish_writers_candidate(self):
        other = self.local.workspace_for("researcher")
        other.write_file("tasks/task-1/report.md", b"researcher")
        result = other.run_command(("git", "-C", "tasks/task-1", "commit", "-m", "Own candidate", "--", "report.md"), 20)
        self.assertEqual(result.exit_code, 0, result)
        target = self.policy.target_for("researcher", "task-1")
        with self.assertRaises(AccessDenied):
            other.run_command(("git", "-C", "tasks/task-1", "push", "--porcelain", "origin",
                               self.candidate["commit_id"] + ":" + target["ref"]), 20)
        self.assertEqual(self.fixture.pushes(self.repository), 0)

    def test_credentials_and_remote_diagnostics_are_not_persisted_or_returned(self):
        self.fixture.fault(self.repository, reject_push=True)
        result = self.push()
        secret = "test-token-never-persist"
        self.assertNotIn(secret, result.stdout + result.stderr)
        self.assertNotIn(secret.encode(), (self.root / "state.sqlite3").read_bytes())
        with self.local._storage.transaction() as db:
            volume = db.execute("SELECT volume FROM git_repositories").fetchone()[0]
        source = "from pathlib import Path; assert all(b'test-token-never-persist' not in p.read_bytes() for p in Path('/state').rglob('*') if p.is_file())"
        self.fixture.docker("run", "--rm", "--network=none", "--read-only", "--user=65534:65534",
                            "--mount", f"type=volume,src={volume},dst=/state,readonly",
                            "--entrypoint=python", self.image, "-I", "-B", "-c", source)

    def test_tls_and_redirect_checks_cannot_be_disabled_by_tool_arguments(self):
        untrusted = replace(self.policy, ca_certificate=None)
        ws = FileLocalTools(self.root, ("writer",), git_runner=DockerGitRunner(remote=untrusted)).workspace_for("writer")
        self.assertIsNone(self.query(ws).exit_code)
        self.assertEqual(self.fixture.pushes(self.repository), 0)
        self.fixture.fault(self.repository, redirect=True)
        result = self.push()
        self.assertEqual(result.exit_code, 1, result)
        self.assertEqual(self.fixture.pushes(self.repository), 0)

    def approval_workflow(self):
        from contracts import CallTool
        from demo.scenarios import AGENTS, open_group
        from demo.workflow import DemoWorkflow
        from local_tools import DockerRunner, create_services
        from test_c_integration import TaskPathAgents

        class ApprovalAgents(TaskPathAgents):
            def decide(self, context):
                action = super().decide(context)
                if isinstance(action, CallTool) and action.name == "git_push":
                    result = next(record.result for record in context.tool_records if record.request.tool_name == "git_commit")
                    args = {key: result.data[key] for key in ("remote_url", "ref", "commit_id", "manifest_sha256")}
                    args["files"] = json.dumps(result.data["files"], sort_keys=True)
                    return CallTool("git_push", args)
                return action

        services = create_services(self.root, (agent.agent_id for agent in AGENTS),
                                   runner=DockerRunner(timeout_seconds=3), git_runner=self.runner)
        external = ApprovedGitAdapter(self.policy)
        workflow = DemoWorkflow(ApprovalAgents(), services.local_tools, services.memory, external)
        return services, external, workflow, open_group(workflow)

    def test_a_approval_publishes_frozen_commit_and_rejection_preserves_artifacts(self):
        from contracts import HumanReply
        from demo.scenarios import CLEAN, USER
        services, external, workflow, group = self.approval_workflow()

        def start():
            update = workflow.start_task(group.conversation_id, USER, CLEAN, "coordinator")
            update = workflow.run_until_blocked(update.task_id, USER)
            self.assertEqual(update.status, "waiting_for_user", workflow.get_run(update.task_id))
            return update

        waiting = start()
        question, = waiting.pending_requests
        self.assertFalse(external.pushes)
        self.assertEqual(self.fixture.pushes(self.repository), 0)
        before = workflow.get_run(waiting.task_id)
        commit_record = next(row for row in before.tool_records if row.request.tool_name == "git_commit")
        expected = commit_record.result.data
        for value in (expected["remote_url"], expected["ref"], expected["commit_id"], expected["manifest_sha256"]):
            self.assertIn(value, question.prompt)
        workspace = services.local_tools.workspace_for(commit_record.request.agent_id)
        workspace.write_file(f"tasks/{waiting.task_id}/clean.py", b"unapproved later version")
        changed = workspace.run_command(("git", "-C", f"tasks/{waiting.task_id}", "commit", "-m", "Later version",
                                         "--", "clean.py"), 20)
        self.assertEqual(changed.exit_code, 0, changed)
        reply = HumanReply(question.task_id, question.request_id, question.conversation_id, USER, "approve")
        workflow.submit_reply(reply)
        workflow.run_until_blocked(waiting.task_id, USER)
        run = workflow.get_run(waiting.task_id)
        self.assertEqual(run.status, "completed", run)
        services.finalize(run)
        self.assertEqual(external.pushes[0].action_id, question.action_id)
        self.assertEqual(self.fixture.git(self.repository, "rev-parse", expected["ref"]).strip(), expected["commit_id"])
        self.assertNotIn("unapproved", self.fixture.git(self.repository, "show", expected["ref"] + ":clean.py"))
        with self.assertRaises(ValueError):
            workflow.submit_reply(reply)
        workflow.run_until_blocked(waiting.task_id, USER)
        self.assertEqual(self.fixture.pushes(self.repository), 1)
        second = start()
        rejected, = second.pending_requests
        workflow.submit_reply(HumanReply(rejected.task_id, rejected.request_id, rejected.conversation_id, USER, "reject"))
        workflow.run_until_blocked(second.task_id, USER)
        run = workflow.get_run(second.task_id)
        self.assertEqual(run.status, "partial", run)
        services.finalize(run)
        self.assertTrue(run.artifacts)
        self.assertEqual(len(external.pushes), 1)
        self.assertEqual(self.fixture.pushes(self.repository), 1)
        self.assertTrue(all(services.local_tools.read_evidence(run.task_id, ref.artifact_id) for ref in run.artifacts))

    def test_d_refuses_changed_target_after_a_has_collected_approval(self):
        from contracts import HumanReply
        from demo.scenarios import CLEAN, USER
        services, external, workflow, group = self.approval_workflow()
        waiting = workflow.start_task(group.conversation_id, USER, CLEAN, "coordinator")
        waiting = workflow.run_until_blocked(waiting.task_id, USER)
        question, = waiting.pending_requests
        external.policy = replace(self.policy, url="https://example.invalid/changed.git")
        workflow.submit_reply(HumanReply(question.task_id, question.request_id, question.conversation_id, USER, "approve"))
        workflow.run_until_blocked(waiting.task_id, USER)
        run = workflow.get_run(waiting.task_id)
        pushed = next(row.result for row in run.tool_records if row.request.tool_name == "git_push")
        self.assertEqual(pushed.status, "denied", pushed)
        self.assertEqual(run.status, "partial", run)
        services.finalize(run)
        self.assertTrue(run.artifacts)
        self.assertFalse(external.pushes)
        self.assertEqual(self.fixture.pushes(self.repository), 0)

    def test_credentials_are_requested_only_for_network_and_never_in_docker_arguments(self):
        from local_tools.docker_runner import _communicate_bounded
        provider = Mock(return_value=GitCredentials("tester", "test-token-never-persist"))
        policy = replace(self.policy, credential_provider=provider)
        runner = DockerGitRunner(remote=policy)
        ws = FileLocalTools(self.root, ("writer",), git_runner=runner).workspace_for("writer")
        seen = []

        def inspect_command(argv, payload, *args):
            request = json.loads(payload)
            self.assertNotIn("test-token-never-persist", " ".join(argv))
            if request["operation"] in {"push", "remote"}:
                self.assertIn("--network=" + self.fixture.network, argv)
                self.assertIsNotNone(request["remote"]["credentials"])
            else:
                self.assertIn("--network=none", argv)
                self.assertIsNone(request["remote"])
            seen.append(request["operation"])
            return _communicate_bounded(argv, payload, *args)

        with patch("local_tools.git_runner._communicate_bounded", side_effect=inspect_command):
            result = ws.run_command(("git", "-C", "tasks/task-1", "rev-parse", "--verify", "HEAD"), 20)
            self.assertEqual(result.exit_code, 0, result)
            provider.assert_not_called()
            result = self.push(workspace=ws)
            self.assertEqual(result.exit_code, 0, result)
            provider.assert_called_once_with(policy.url)
        self.assertEqual(seen, ["verify", "push"])

    def test_version_three_upgrade_keeps_real_offline_candidate(self):
        with self.local._storage.transaction() as db:
            db.execute("DROP TABLE git_publications")
            db.execute("PRAGMA user_version=3")
        upgraded = FileLocalTools(self.root, ("writer",), git_runner=self.runner)
        result = self.push(workspace=upgraded.workspace_for("writer"))
        self.assertEqual(result.exit_code, 0, result)
        self.assertEqual(json.loads(result.stdout)["expected_oid"], self.candidate["commit_id"])
        with upgraded._storage.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)


if __name__ == "__main__":
    unittest.main()
