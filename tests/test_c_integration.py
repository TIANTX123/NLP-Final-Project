"""C handoff checks. A/B are demo implementations; network/Git fixtures are explicit."""

from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path, PurePosixPath
import tempfile
import unittest
from unittest.mock import patch

from contracts import AgentOutcome, CallTool, Finish, HumanReply, Subtask, ToolRecord, ToolRequest, ToolResult
from demo.evaluate import DemoEvaluator
from demo.scenarios import AGENTS, CLEAN, COMPARE, FOLLOW_UP, DemoAgents, USER, make_case, open_group
from demo.services import DemoExternalTools, failed, succeeded
from demo.workflow import DemoWorkflow
from local_tools import DockerRunner, create_services
from local_tools.docker_runner import SandboxUnavailable


class TaskPathAgents(DemoAgents):
    """Test-only B adapter: show existing demo decisions how to use task-relative paths.

    Production B should choose these paths itself from its task context. Never
    install this adapter as a real model service or change its recorded evidence.
    """

    def decide(self, context):
        references = {ref.artifact_id: ref for ref in context.artifacts}
        for record in context.tool_records:
            references.update((ref.artifact_id, ref) for ref in record.result.artifacts)
        for step in context.subtasks:
            references.update((ref.artifact_id, ref) for ref in step.artifacts)

        def short(ref):
            return replace(ref, name=PurePosixPath(ref.name).name)

        view = replace(context,
            artifacts=tuple(short(ref) for ref in context.artifacts),
            subtasks=tuple(replace(step, artifacts=tuple(short(ref) for ref in step.artifacts)) for step in context.subtasks),
            tool_records=tuple(replace(record, result=replace(record.result,
                              artifacts=tuple(short(ref) for ref in record.result.artifacts)))
                               for record in context.tool_records))
        decision = super().decide(view)
        if isinstance(decision, Finish):
            return replace(decision, artifacts=tuple(references[ref.artifact_id] for ref in decision.artifacts))
        if isinstance(decision, CallTool) and context.task_id:
            args = dict(decision.arguments)
            if decision.name in {"create_file", "update_file", "read_file", "delete_file", "inspect_input", "test_script", "run_script"}:
                for field in ("path", "script"):
                    if field in args:
                        args[field] = f"tasks/{context.task_id}/{args[field]}"
            if decision.name == "run_script":
                args["output"] = f"tasks/{context.task_id}/cleaned.txt"
            return replace(decision, arguments=args)
        return decision


class SimulatedGitExternal(DemoExternalTools):
    """Explicitly FAKE Git to test A's approval routing; no commits or pushes happen."""

    def __init__(self):
        super().__init__()
        self.commits = {}

    def execute(self, request, workspace):
        if request.tool_name == "git_commit":
            content = workspace.read_artifact(request.arguments["artifact_id"])
            commit = "simulated-" + sha256(content).hexdigest()[:12]
            self.commits[request.task_id] = commit
            return succeeded(request, commit_id=commit, simulated=True)
        if request.tool_name == "git_push":
            self.pushes.append(request)
            if request.arguments["commit_id"] != self.commits.get(request.task_id):
                return failed(request, "模拟提交编号不匹配。")
            if request.arguments["target"] == "demo-unavailable":
                return failed(request, "模拟远端不可用。")
            return succeeded(request, commit_id=request.arguments["commit_id"], simulated=True)
        return super().execute(request, workspace)


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "runtime"
        self.services = create_services(self.root, (agent.agent_id for agent in AGENTS))

    def test_factory_shares_identity_domain_and_supports_single_use_iterables(self):
        for agent in AGENTS:
            self.services.local_tools.workspace_for(agent.agent_id)
            self.assertEqual(self.services.memory.recall(agent.agent_id, "清洗文本"), ())
        with self.assertRaises(PermissionError):
            self.services.memory.recall("outsider", "清洗文本")

    def test_real_comparison_pipeline_publishes_before_evaluation(self):
        workflow = DemoWorkflow(TaskPathAgents(), self.services.local_tools,
                                self.services.memory, DemoExternalTools())
        group = open_group(workflow)
        update = workflow.start_task(group.conversation_id, USER, COMPARE, "coordinator")
        update = workflow.run_until_blocked(update.task_id, USER)
        question, = update.pending_requests
        self.assertEqual(workflow.conversations[question.conversation_id].kind, "direct")
        workflow.submit_reply(HumanReply(question.task_id, question.request_id,
                                        question.conversation_id, USER, "answer", "Linux"))
        update = workflow.run_until_blocked(update.task_id, USER)
        self.assertEqual(update.status, "completed", workflow.get_run(update.task_id))
        run = workflow.get_run(update.task_id)
        self.assertFalse(run.memory_errors)
        with self.assertRaises(PermissionError):
            self.services.local_tools.read_evidence(run.task_id, run.artifacts[0].artifact_id)
        self.services.finalize(run)
        case = namespaced_case(run, "linux")
        evaluated = DemoEvaluator().evaluate_case(case, run, self.services.local_tools.read_evidence)
        self.assertTrue(evaluated.goal_passed, evaluated)
        self.assertTrue(all(message.conversation_id == group.conversation_id for message in run.messages))
        # UI accesses exactly the owning Agent's IDs; no all-Agent entries dictionary.
        for change in run.memory_updates:
            entries = self.services.memory.read_entries(change.agent_id, change.changed_memory_ids)
            self.assertEqual(tuple(entry.memory_id for entry in entries), change.changed_memory_ids)

    def test_memory_ui_reader_rejects_foreign_ids(self):
        now = datetime.now(timezone.utc)
        step = Subtask("step", "task", None, "user", "writer", "清洗文本", (), "completed")
        request = ToolRequest("task", "step", "action", "writer", "inspect_input", {"path": "input.txt"})
        record = ToolRecord(request, ToolResult("task", "action", "succeeded", {}), now, now)
        outcome = AgentOutcome("task", "writer", "清洗文本", "completed", (step,), (record,), (), "完成", None)
        learned = self.services.memory.learn(outcome)
        own = self.services.memory.read_entries("writer", learned.changed_memory_ids)
        self.assertTrue(own)
        with self.assertRaises(PermissionError):
            self.services.memory.read_entries("researcher", learned.changed_memory_ids)
        with self.assertRaises(PermissionError):
            self.services.memory.read_entries("writer", ("missing",))

    def test_backend_unavailable_matches_a_error_handling_contract(self):
        self.assertIsInstance(SandboxUnavailable("no Docker"), OSError)


def namespaced_case(run, platform="windows"):
    case = make_case(run.goal, platform)
    criteria = tuple(replace(criterion, expected={**criterion.expected,
                     "name": f"tasks/{run.task_id}/{criterion.expected['name']}"})
                     if criterion.rule == "artifact_equals" else criterion for criterion in case.criteria)
    return replace(case, criteria=criteria)


@unittest.skipUnless(os.environ.get("NLP_C_DOCKER_TESTS") == "1", "opt-in C end-to-end Docker checks")
class FullCPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "runtime"
        self.services = create_services(self.root, (agent.agent_id for agent in AGENTS),
                                        runner=DockerRunner(timeout_seconds=3))
        self.external = SimulatedGitExternal()
        self.agents = TaskPathAgents()
        self.workflow = DemoWorkflow(self.agents, self.services.local_tools,
                                     self.services.memory, self.external)
        self.group = open_group(self.workflow)

    def start(self, goal):
        update = self.workflow.start_task(self.group.conversation_id, USER, goal, "coordinator")
        return self.workflow.run_until_blocked(update.task_id, USER)

    def answer(self, update, kind):
        question, = update.pending_requests
        self.workflow.submit_reply(HumanReply(question.task_id, question.request_id,
                                            question.conversation_id, USER, kind))
        self.workflow.run_until_blocked(update.task_id, USER)
        run = self.workflow.get_run(update.task_id)
        self.services.finalize(run)
        return run

    def test_repeated_tasks_memory_approvals_and_failure_preserve_real_artifacts(self):
        first = self.start(CLEAN)
        self.assertEqual(first.status, "waiting_for_user")
        self.assertFalse(self.external.pushes)
        completed = self.answer(first, "approve")
        self.assertEqual(completed.status, "completed", completed)
        self.assertFalse(completed.memory_errors)
        self.assertEqual(len(self.external.pushes), 1)
        test_statuses = [record.result.status for record in completed.tool_records if record.request.tool_name == "test_script"]
        self.assertEqual(test_statuses, ["failed", "succeeded"])
        self.assertTrue(DemoEvaluator().evaluate_case(namespaced_case(completed), completed,
                        self.services.local_tools.read_evidence).goal_passed)
        original = {ref.artifact_id: self.services.local_tools.read_evidence(completed.task_id, ref.artifact_id)
                    for ref in completed.artifacts}

        # Reconstruct C with the same root; retain A's state and wire in the new services.
        self.services = create_services(self.root, (agent.agent_id for agent in AGENTS), runner=DockerRunner())
        self.workflow.local = self.services.local_tools
        self.workflow.memory = self.services.memory
        for spec in self.services.local_tools.list_tools():
            self.workflow.tools[spec.name] = (spec, self.services.local_tools)
        second = self.answer(self.start(FOLLOW_UP), "reject")
        self.assertEqual(second.status, "partial", second)
        self.assertTrue(second.recalled_memory_ids)
        self.assertFalse(second.memory_errors)
        self.assertEqual(len(self.external.pushes), 1)
        self.assertEqual([record.result.status for record in second.tool_records if record.request.tool_name == "test_script"], ["succeeded"])
        self.assertIn(b"beta\ngamma\n", [self.services.local_tools.read_evidence(second.task_id, ref.artifact_id) for ref in second.artifacts])
        for ref in completed.artifacts:
            self.assertEqual(self.services.local_tools.read_evidence(completed.task_id, ref.artifact_id), original[ref.artifact_id])

        self.agents.push_failure = True
        third = self.answer(self.start(CLEAN), "approve")
        self.assertEqual(third.status, "partial", third)
        self.assertTrue(third.artifacts)
        self.assertFalse(third.memory_errors)
        self.assertEqual(third.tool_records[-1].result.status, "failed")

    def test_memory_failure_does_not_invalidate_delivery(self):
        update = self.start(CLEAN)
        with patch.object(self.services.memory, "learn", side_effect=OSError("memory storage unavailable")):
            run = self.answer(update, "approve")
        self.assertEqual(run.status, "completed")
        self.assertTrue(run.memory_errors)
        self.assertTrue(self.services.local_tools.read_evidence(run.task_id, run.artifacts[0].artifact_id))

    def test_original_fake_git_commands_fail_explicitly_with_real_workspace(self):
        # The current D demo issues ('git','commit') and is not a real Git adapter.
        original = DemoExternalTools()
        self.workflow.external = original
        for spec in original.list_tools():
            self.workflow.tools[spec.name] = (spec, original)
        update = self.start(CLEAN)
        self.assertEqual(update.status, "partial", self.workflow.get_run(update.task_id))
        run = self.workflow.get_run(update.task_id)
        self.services.finalize(run)
        commit = next(row for row in run.tool_records if row.request.tool_name == "git_commit")
        self.assertEqual(commit.result.status, "failed")
        self.assertTrue(run.artifacts)
        self.assertFalse(original.pushes)


if __name__ == "__main__":
    unittest.main()
