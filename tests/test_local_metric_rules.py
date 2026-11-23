"""Deterministic per-step checks, legacy compatibility and zero external work."""
from dataclasses import replace
from datetime import datetime,timezone
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from contracts import ArtifactRef,ToolRequest,ToolResult,ToolRecord,Finish
from evaluation.evidence import subtasks
from evaluation.metrics import collect_metrics,save_metrics
from tests import test_v2


class LocalMetricRulesTests(unittest.TestCase):
    def setUp(self):
        self.fixture=test_v2.V2MetricsTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.rt=self.fixture.make_runtime(lambda ctx:Finish('completed','done'))
        self.task=self.rt.workflow.start_task(self.rt.group_id,'user','goal','lead').task_id
        self.rt.workflow.run_until_blocked(self.task,'user')
        self.state=self.rt.workflow.runs[self.task]
        self.root=self.state.steps[self.state.root_id]
        self.child=replace(self.root,subtask_id='child',parent_subtask_id=self.root.subtask_id,assignee_id='writer',status='completed')
        self.state.steps['child']=self.child
        self.operations=self.state.operations

    def record(self,tool,data,status='succeeded',*,step='child',agent='writer',args=None):
        now=datetime.now(timezone.utc)
        request=ToolRequest(self.task,step,str(len(self.operations)),agent,tool,args or {})
        self.operations.append(ToolRecord(request,ToolResult(self.task,request.action_id,status,data),now,now))

    def verdicts(self,**kwargs):return {r['subtask_id']:r for r in subtasks(self.rt.workflow.get_run(self.task),**kwargs)}

    def test_legacy_human_flags_never_count(self):
        self.rt.workflow.verification_overrides[self.task]={'child':True}
        self.rt.workflow.acceptance[self.task]=[dict(description='quality',rule='human_confirmed',expected=True)]
        report=collect_metrics(self.rt,self.task)
        self.assertEqual(report['subtasks_passed'],0)
        self.assertEqual(report['goal_status'],'unverified')

    def test_actual_script_tests_count_for_app_developer(self):
        self.record('test_script',dict(tests_run=2,tests_passed=2,tests_failed=0,tests_errors=0),args={'script':'app.py'})
        result=self.verdicts(application_bound=True)['child']
        self.assertEqual(result['status'],'passed')
        self.assertIn('不代表网页交互',result['checks'][0]['evidence'])

    def test_missing_or_all_skipped_test_counts_do_not_pass(self):
        for data in ({'tests_run':5},{'tests_run':3,'tests_passed':0,'tests_failed':0,'tests_errors':0},{'tests_run':0,'tests_passed':1,'tests_failed':0,'tests_errors':0}):
            with self.subTest(data=data):
                self.operations.clear();self.record('test_script',data)
                self.assertEqual(self.verdicts()['child']['status'],'unverified')

    def test_corrected_same_step_test_replaces_previous_failure(self):
        self.record('test_script',{},'failed',args={'script':'app.py'})
        self.record('test_script',dict(tests_run=1,tests_passed=1,tests_failed=0,tests_errors=0),args={'script':'app.py'})
        self.assertEqual(self.verdicts()['child']['status'],'passed')

    def test_same_agent_and_script_do_not_mix_different_steps(self):
        self.state.steps['other']=replace(self.child,subtask_id='other')
        self.record('test_script',{},'failed',args={'script':'app.py'})
        self.record('test_script',dict(tests_run=1,tests_passed=1,tests_failed=0,tests_errors=0),step='other',args={'script':'app.py'})
        rows=self.verdicts()
        self.assertEqual(rows['child']['status'],'failed')
        self.assertEqual(rows['other']['status'],'passed')

    def test_other_step_browser_failure_does_not_discard_backend_test(self):
        self.state.steps['qa']=replace(self.child,subtask_id='qa',assignee_id='reviewer')
        self.record('test_script',dict(tests_run=1,tests_passed=1,tests_failed=0,tests_errors=0))
        self.record('test_browser',{'browser':{'status':'failed'}},'failed',step='qa',agent='reviewer')
        rows=self.verdicts(application_bound=True)
        self.assertEqual(rows['child']['status'],'passed')
        self.assertEqual(rows['qa']['status'],'failed')
        self.assertEqual(collect_metrics(self.rt,self.task)['goal_status'],'failed')

    def test_only_registered_formal_start_and_readiness_count_for_publisher(self):
        formal={'publisher_id':'writer','runtime_app_id':'formal'}
        self.record('start_app',{'state':'running'},args={'app_id':'test','purpose':'test'})
        self.record('web_readiness',{'browser':{'status':'passed'}},args={'app_id':'test'})
        self.assertEqual(self.verdicts(formal_application=formal)['child']['status'],'unverified')
        self.record('start_app',{'state':'running'},args={'app_id':'formal'})
        self.assertEqual(self.verdicts(formal_application=formal)['child']['status'],'unverified')
        self.record('web_readiness',{'browser':{'status':'passed'}},args={'app_id':'formal'})
        self.assertEqual(self.verdicts(formal_application=formal)['child']['status'],'passed')

    def test_explicit_file_content_rule_and_missing_reader(self):
        ref=ArtifactRef('file','writer','tasks/current/result.txt','text/plain')
        self.state.steps['child']=replace(self.child,artifacts=(ref,))
        criteria=[dict(rule='artifact_contains',expected={'name':ref.name,'text':'15'})]
        self.assertEqual(self.verdicts(criteria=criteria,read_artifact=lambda ref:b'15')['child']['status'],'passed')
        self.assertEqual(self.verdicts(criteria=criteria,read_artifact=lambda ref:b'14')['child']['status'],'failed')
        self.assertEqual(self.verdicts(read_artifact=lambda ref:b'15')['child']['status'],'unverified')
        def missing(ref):raise PermissionError('not readable')
        self.assertEqual(self.verdicts(criteria=criteria,read_artifact=missing)['child']['status'],'unverified')

    def test_file_failure_is_not_hidden_by_passing_script_test(self):
        ref=ArtifactRef('file','writer','result.txt','text/plain')
        self.state.steps['child']=replace(self.child,artifacts=(ref,))
        self.record('test_script',dict(tests_run=1,tests_passed=1,tests_failed=0,tests_errors=0))
        criteria=[dict(rule='artifact_equals',expected={'name':ref.name,'text':'15'})]
        self.assertEqual(self.verdicts(criteria=criteria,read_artifact=lambda ref:b'bad')['child']['status'],'failed')

    def test_running_and_failed_steps_keep_denominator(self):
        self.state.steps['child']=replace(self.child,status='running')
        self.state.steps['other']=replace(self.child,subtask_id='other',status='declined')
        report=collect_metrics(self.rt,self.task)
        self.assertEqual(report['subtasks_total'],2)
        self.assertEqual(report['subtasks_unverified'],1)
        self.assertEqual(report['subtasks_passed'],0)

    def test_refresh_and_export_call_no_model_network_browser_or_task_tools(self):
        self.rt.workflow.acceptance[self.task]=[dict(description='quality',rule='quality_llm',expected={})]
        with patch('agents.llm_client.DeepSeekClient.chat',side_effect=AssertionError('model')),patch('urllib.request.urlopen',side_effect=AssertionError('network')),patch('evaluation.browser_checks.browser_check',side_effect=AssertionError('browser')),patch.object(self.rt.workflow.local,'execute',side_effect=AssertionError('tool')):
            one,_=save_metrics(self.rt,self.task);two=collect_metrics(self.rt,self.task)
        self.assertEqual(one['elapsed_seconds'],two['elapsed_seconds'])
        self.assertEqual(two['goal_status'],'unverified')
        self.assertEqual(two['assessment_method'],'local_rules')


if __name__=='__main__':unittest.main()
