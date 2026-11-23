"""v2 integration regressions: real A/C, deterministic decisions, no paid API."""
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from contracts import CallTool, Finish, HumanReply, Participant, SendMessage
from evaluation.metrics import collect_metrics, save_metrics
from evaluation.service import RealEvaluator, Criterion, EvaluationCase
from tests.test_runtime import RuntimeTests
from tests.test_git_adapter import AdapterTests
from workflow.engine import create_workflow


class V2MetricsTests(unittest.TestCase):
    def setUp(self):
        self.case=RuntimeTests(); self.case.setUp(); self.addCleanup(self.case.doCleanups)

    def make_runtime(self, callback):
        workflow, group=self.case.workflow(callback)
        return SimpleNamespace(root=Path(self.case.temp.name), workflow=workflow,
                               evaluator=RealEvaluator(), services=self.case.services, group_id=group)

    def test_metrics_no_false_success_and_export(self):
        rt=self.make_runtime(lambda ctx: Finish('completed','answer'))
        update=rt.workflow.start_task(rt.group_id,'user','goal','lead')
        rt.workflow.acceptance[update.task_id]=[dict(description='usable',rule='manual',expected=None)]
        rt.workflow.run_until_blocked(update.task_id,'user')
        report,summary=save_metrics(rt,update.task_id)
        self.assertEqual(report['goal_status'],'unverified')
        self.assertIsNone(report['subtask_completion_rate'])
        self.assertGreaterEqual(report['elapsed_seconds'],0)
        self.assertEqual(summary['goal_completion_rate'],0)
        rt.workflow.acceptance[update.task_id][0]=dict(description='usable',rule='human_confirmed',expected=True)
        report,summary=save_metrics(rt,update.task_id)
        # A legacy manual flag cannot become automatic evidence.
        self.assertEqual(summary['goal_completion_rate'],0)
        self.assertEqual(json.loads((rt.root/'tasks'/update.task_id/'metrics.json').read_text(encoding='utf8'))['goal_status'],'unverified')

    def test_failed_and_declined_steps_keep_denominator(self):
        rt=self.make_runtime(lambda ctx: Finish('failed','failure'))
        update=rt.workflow.start_task(rt.group_id,'user','goal','lead')
        root=rt.workflow.runs[update.task_id].steps.copy().popitem()[1]
        rt.workflow.run_until_blocked(update.task_id,'user')
        run=rt.workflow.runs[update.task_id]
        for index,status in enumerate(('completed','failed','declined')):
            run.steps[str(index)]=replace(root,subtask_id=str(index),parent_subtask_id=root.subtask_id,status=status)
        report=collect_metrics(rt,update.task_id)
        self.assertEqual((report['subtasks_passed'],report['subtasks_total']),(0,3))
        self.assertEqual(report['subtasks_executed'],1)
        self.assertEqual(report['subtasks_unverified'],1)
        self.assertEqual(report['goal_status'],'failed')

    def test_evaluator_advances_more_than_eight_actions(self):
        calls=[]
        def decide(ctx):
            calls.append(1)
            return SendMessage(ctx.conversations[0].conversation_id,'progress') if len(calls)<11 else Finish('completed','done')
        rt=self.make_runtime(decide)
        result=rt.evaluator.run_suite((EvaluationCase('case','goal',(Criterion('c','done','goal','task_completed',True),)),),rt.workflow,rt.services.local_tools.read_evidence,lambda q:None)
        self.assertTrue(result.cases[0].goal_passed)
        self.assertEqual(len(calls),11)

    def test_share_to_member_without_subtask_is_publishable(self):
        def decide(ctx):
            if not ctx.tool_records:return CallTool('create_file',dict(path=f'tasks/{ctx.task_id}/report.md',text='data'))
            if len(ctx.tool_records)==1:return CallTool('share_artifact',dict(artifact_id=ctx.tool_records[0].result.artifacts[0].artifact_id,receiver='reviewer'))
            return Finish('completed','done',ctx.tool_records[0].result.artifacts)
        rt=self.make_runtime(decide)
        update=rt.workflow.start_task(rt.group_id,'user','goal','lead')
        update=rt.workflow.run_until_blocked(update.task_id,'user')
        self.assertEqual(update.status,'completed')
        ref=rt.workflow.get_run(update.task_id).artifacts[0]
        self.assertEqual(rt.services.local_tools.read_evidence(update.task_id,ref.artifact_id),b'data')


class FormalGitApprovalTests(unittest.TestCase):
    def test_restored_approved_or_checkpoint_paused_push_can_be_rejected(self):
        from agents.llm_client import DeepSeekClient
        from agents.roles import RoleConfig, ScenarioPack
        from workflow.bootstrap import Runtime
        from workflow.sessions import save_session, load_session
        for mode in ('approved','checkpoint'):
            with self.subTest(mode=mode):
                fixture=AdapterTests(); fixture.setUp()
                try:
                    class Agents:
                        def list_agents(self):
                            from contracts import AgentSpec
                            return tuple(AgentSpec(key,key,()) for key in ('writer','reader'))
                        def decide(self,ctx):
                            return CallTool('git_commit',dict(artifact_id=fixture.ref.artifact_id,message='snapshot')) if not ctx.tool_records else CallTool('git_push',ctx.tool_records[0].result.data['push_arguments'])
                    agents=Agents()
                    workflow=create_workflow(agents,fixture.local,fixture.services.memory,fixture.adapter)
                    group=workflow.open_conversation('user','group',(Participant('user','human'),Participant('writer','agent'),Participant('reader','agent')))
                    pack=ScenarioPack.from_roles(tuple(RoleConfig(k,k,'role') for k in ('writer','reader')),coordinator_id='writer')
                    # Write team.json through the normal assembler, using only offline test services.
                    with patch('workflow.bootstrap.assemble_services',return_value=(fixture.services,fixture.adapter,{})), patch.object(DeepSeekClient,'from_env',return_value=DeepSeekClient('test')):
                        from workflow.bootstrap import build_runtime
                        rt=build_runtime(pack,fixture.root)
                        rt.workflow=workflow
                        update=workflow.start_task(group.conversation_id,'user','publish','writer')
                        update=workflow.run_until_blocked(update.task_id,'user')
                        question=update.pending_requests[0]
                        pending=workflow.runs[update.task_id].waiting[question.request_id]
                        workflow.submit_reply(HumanReply(update.task_id,question.request_id,group.conversation_id,'user','approve'))
                        if mode=='checkpoint':
                            workflow.runs[update.task_id].approved.clear()
                            workflow.retry_effect=pending.action
                            workflow.retry_spec=pending.spec
                        save_session(rt)
                        restored=load_session(rt.root)
                        run=restored.workflow.runs[update.task_id]
                        fresh=next(iter(run.waiting.values()))
                        self.assertNotEqual(fresh.action.action_id,pending.action.action_id)
                        restored.workflow.submit_reply(HumanReply(update.task_id,fresh.question.request_id,group.conversation_id,'user','reject'))
                        self.assertEqual(restored.workflow.get_run(update.task_id).tool_records[-1].result.status,'denied')
                finally:
                    fixture.doCleanups()

    def test_real_a_uses_exact_c_question_and_records_approval(self):
        fixture=AdapterTests(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        class Agents:
            def list_agents(self):
                from contracts import AgentSpec
                return tuple(AgentSpec(key,key,()) for key in ('writer','reader'))
            def decide(self,ctx):
                if not ctx.tool_records:return CallTool('git_commit',dict(artifact_id=fixture.ref.artifact_id,message='snapshot'))
                if len(ctx.tool_records)==1:return CallTool('git_push',ctx.tool_records[0].result.data['push_arguments'])
                return Finish('completed','published')
        workflow=create_workflow(Agents(),fixture.local,fixture.services.memory,fixture.adapter)
        group=workflow.open_conversation('user','group',(Participant('user','human'),Participant('writer','agent'),Participant('reader','agent')))
        update=workflow.start_task(group.conversation_id,'user','publish','writer')
        update=workflow.run_until_blocked(update.task_id,'user')
        question=update.pending_requests[0]
        self.assertIn('manifest_sha256',question.prompt)
        pending=workflow.runs[update.task_id].waiting[question.request_id]
        workflow.submit_reply(HumanReply(update.task_id,question.request_id,group.conversation_id,'user','approve'))
        with patch.object(fixture.ws,'run_command',return_value=fixture.proof(pending.action)):
            result=workflow.run_until_blocked(update.task_id,'user')
        self.assertEqual(result.status,'completed')
        self.assertEqual(workflow.get_run(update.task_id).tool_records[-1].result.status,'succeeded')


if __name__=='__main__': unittest.main()
