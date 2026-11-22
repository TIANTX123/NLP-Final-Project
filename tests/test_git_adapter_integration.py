"""Production C adapter against real Git/HTTPS; optional pinned actual D branch.

NLP_C_D_BRANCH_TESTS=1 loads reviewed D code from local Git objects only. It
neither switches branches nor fetches/uploads anything. Network providers are
injected fixtures; all Git traffic stays on an internal Docker network.
"""

from dataclasses import replace
import os
from pathlib import Path
import subprocess
import tempfile
from types import ModuleType
import unittest
from unittest.mock import patch

from contracts import CallTool, HumanReply, ToolRequest
from demo.services import DemoExternalTools
from demo.workflow import DemoWorkflow, Waiting
from local_tools import DockerGitRunner, DockerRunner, create_services
from local_tools.workspace import CommandResult
from git_https_fixture import HTTPSGitFixture


DEV_D_COMMIT = "7cb850342e82c2f24cb467bdef125d2d16089094"


def external_fixture():
    if os.environ.get("NLP_C_D_BRANCH_TESTS") != "1":
        return DemoExternalTools()
    repo = Path(__file__).resolve().parents[1]
    source = subprocess.run(["git", "show", DEV_D_COMMIT + ":external_tools/service.py"],
                            cwd=repo, check=True, capture_output=True, text=True, timeout=10).stdout
    module = ModuleType("dev_d_reviewed_fixture")
    exec(compile(source, "dev-d@" + DEV_D_COMMIT + "/external_tools/service.py", "exec"), module.__dict__)
    return module.RealExternalTools(
        search_providers=(("fixture", lambda query, count: [{"title": "Fixture", "url": "https://example.com/source.txt", "snippet": "Data"}]),),
        fetcher=lambda url: ("Fixture", "downloaded fixture"), http_get=lambda url: b"fixture")


class ApprovalWorkflow(DemoWorkflow):
    """Test-only A assembly showing two trusted hooks; not formal A's code."""

    def _wait(self, run, step, conversation_id, prompt, action=None):
        if action is None or action.tool_name != "git_push":
            return super()._wait(run, step, conversation_id, prompt, action)
        question = self.external.prepare_approval(action, conversation_id=conversation_id, recipient_id=run.user_id)
        super()._wait(run, step, conversation_id, question.prompt, action)
        old = next(w for w in run.waiting.values() if w.action == action)
        del run.waiting[old.question.request_id]
        run.waiting[question.request_id] = Waiting(question, old.since, action)

    def submit_reply(self, reply):
        pending = self.runs[reply.task_id].waiting.get(reply.request_id)
        result = super().submit_reply(reply)  # authenticates owner and active conversation first
        if pending.action is not None and pending.action.tool_name == "git_push":
            self.external.record_reply(reply)
        return result


@unittest.skipUnless(os.environ.get("NLP_C_GIT_TESTS") == "1", "opt-in real C/D adapter Git tests")
class AdapterIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = HTTPSGitFixture(DockerGitRunner()._runtime._resolve_image()).start()

    @classmethod
    def tearDownClass(cls):
        cls.fixture.stop()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repository = self.fixture.new_repository()
        self.policy = self.fixture.policy(self.repository)
        self.runner = DockerGitRunner(remote=self.policy)
        self.services = create_services(self.root, ("writer", "researcher"), git_runner=self.runner)
        self.ws = self.services.local_tools.workspace_for("writer")
        self.delegate = external_fixture()
        self.adapter = self.services.external_tools(self.delegate)
        self.addCleanup(self.remove_volumes)

    def remove_volumes(self):
        with self.services.local_tools._storage.transaction() as db:
            volumes = [r[0] for r in db.execute("SELECT volume FROM git_repositories")]
        for volume in volumes:
            self.fixture.docker("volume", "rm", volume)

    def candidate(self):
        ref = self.ws.write_file("tasks/source/report.md", b"selected old bytes")
        self.ws.write_file(ref.name, b"later unapproved bytes")
        request = ToolRequest("任务/一", "step", "commit", "writer", "git_commit",
                              {"artifact_id": ref.artifact_id, "message": "Selected snapshot", "path": "docs/report.md"})
        result = self.adapter.execute(request, self.ws)
        self.assertEqual(result.status, "succeeded", result)
        return replace(request, action_id="push", tool_name="git_push", arguments=result.data["push_arguments"])

    def approve(self, request):
        question = self.adapter.prepare_approval(request, conversation_id="direct", recipient_id="user")
        self.adapter.record_reply(HumanReply(question.task_id, question.request_id, question.conversation_id, "user", "approve"))

    def test_real_commit_approved_push_and_read_only_status_with_d_delegate(self):
        if os.environ.get("NLP_C_D_BRANCH_TESTS") == "1":
            ref = self.ws.write_file("legacy.md", b"legacy")
            old = ToolRequest("legacy", "s", "a", "writer", "git_commit", {"artifact_id": ref.artifact_id, "message": "Legacy"})
            with self.assertRaises(PermissionError):
                self.delegate.execute(old, self.ws)
            search = replace(old, tool_name="search", arguments={"query": "fixture"})
            self.assertEqual(self.adapter.execute(search, self.ws).data["provider"], "fixture")
            download = replace(old, tool_name="download", arguments={"source": "https://example.com/source.txt"})
            self.assertEqual(self.adapter.execute(download, self.ws).status, "succeeded")
        with patch.object(self.delegate, "execute", side_effect=AssertionError("Legacy Git handler must not run")):
            request = self.candidate()
            self.assertEqual(self.adapter.execute(request, self.ws).status, "denied")
            self.assertEqual(self.fixture.pushes(self.repository), 0)
            self.approve(request)
            result = self.adapter.execute(request, self.ws)
            self.assertEqual(result.status, "succeeded", result)
            self.assertEqual(self.fixture.git(self.repository, "show", request.arguments["ref"] + ":docs/report.md"), "selected old bytes")
            self.assertEqual(self.fixture.git(self.repository, "ls-tree", "-r", "--name-only", request.arguments["ref"]), "docs/report.md\n")
            self.assertEqual(self.adapter.execute(request, self.ws), result)
            status = replace(request, action_id="status", tool_name="git_status", arguments={"commit_id": request.arguments["commit_id"]})
            self.assertEqual(self.adapter.execute(status, self.ws).status, "succeeded")
            self.assertEqual(self.fixture.pushes(self.repository), 1)

    def test_actual_lost_ack_stays_unknown_until_restart_read_only_check(self):
        request = self.candidate()
        self.approve(request)
        original = self.runner.execute
        def lose_host_ack(*args):
            result = original(*args)
            return CommandResult(None, "", "host lost acknowledgement", False) if args[2] == "push" else result
        with patch.object(self.runner, "execute", side_effect=lose_host_ack):
            self.assertEqual(self.adapter.execute(request, self.ws).status, "unknown")
        self.assertEqual(self.fixture.pushes(self.repository), 1)
        restarted = create_services(self.root, ("writer", "researcher"), git_runner=DockerGitRunner(remote=self.policy))
        adapter, workspace = restarted.external_tools(self.delegate), restarted.local_tools.workspace_for("writer")
        self.assertEqual(adapter.execute(request, workspace).status, "unknown")
        status = replace(request, action_id="status", tool_name="git_status", arguments={"commit_id": request.arguments["commit_id"]})
        self.assertEqual(adapter.execute(status, workspace).status, "succeeded")
        self.assertEqual(self.fixture.pushes(self.repository), 1)
        self.fixture.git(self.repository, "update-ref", "-d", request.arguments["ref"])
        self.assertEqual(adapter.execute(replace(status, action_id="status-2"), workspace).status, "failed")
        self.assertEqual(self.fixture.pushes(self.repository), 1)

    def test_demo_a_approval_hooks_complete_and_publish_evidence_and_reject(self):
        from demo.scenarios import AGENTS, CLEAN, USER, open_group
        from test_c_integration import TaskPathAgents

        class ContractAgents(TaskPathAgents):
            def decide(self, context):
                action = super().decide(context)
                if isinstance(action, CallTool) and action.name == "git_commit":
                    return replace(action, arguments={**action.arguments, "message": "Validated script"})
                if isinstance(action, CallTool) and action.name == "git_push":
                    commit = next(r.result for r in reversed(context.tool_records) if r.request.tool_name == "git_commit")
                    return replace(action, arguments=commit.data["push_arguments"])
                return action

        services = create_services(self.root, (a.agent_id for a in AGENTS), runner=DockerRunner(), git_runner=self.runner)
        external = services.external_tools(self.delegate)
        workflow = ApprovalWorkflow(ContractAgents(), services.local_tools, services.memory, external)
        group = open_group(workflow)
        for kind, expected in (("approve", "completed"), ("reject", "partial")):
            update = workflow.start_task(group.conversation_id, USER, CLEAN, "coordinator")
            update = workflow.run_until_blocked(update.task_id, USER)
            self.assertEqual(update.status, "waiting_for_user", workflow.get_run(update.task_id))
            question, = update.pending_requests
            record = next(r for r in workflow.get_run(update.task_id).tool_records if r.request.tool_name == "git_commit")
            self.assertIn(record.result.data["commit_id"], question.prompt)
            reply = HumanReply(question.task_id, question.request_id, question.conversation_id, USER, kind)
            with self.assertRaises(PermissionError):
                workflow.submit_reply(replace(reply, sender_id="stranger"))
            workflow.submit_reply(reply)
            workflow.run_until_blocked(update.task_id, USER)
            run = workflow.get_run(update.task_id)
            self.assertEqual(run.status, expected, run)
            services.finalize(run)
            for artifact in run.artifacts:
                self.assertTrue(services.local_tools.read_evidence(run.task_id, artifact.artifact_id))
            self.assertFalse(run.memory_errors)
        self.assertEqual(self.fixture.pushes(self.repository), 1)


if __name__ == "__main__":
    unittest.main()
