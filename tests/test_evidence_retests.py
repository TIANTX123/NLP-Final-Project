"""Current-version retests, path diagnostics and protection against unrelated success."""
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from contracts import ArtifactRef, ToolRequest, ToolResult, ToolRecord, Subtask, TaskRun
from evaluation.evidence import subtasks, browser_evidence
from local_tools import FileLocalTools
from local_tools.docker_runner import DockerRunner, Execution
from local_tools.workspace import CommandResult

SCRIPT='tasks/current/app.py';TEST='tasks/current/test_app.py'


def plan(selector='#submit',value='created',criterion='booking'):
    return [{'name':'create','criterion_ids':[criterion], 'steps':[{'action':'click','selector':selector},{'action':'assert_text','selector':'#result','value':value}]}]


class RetestTests(unittest.TestCase):
    def setUp(self):self.records=[];self.now=datetime.now(timezone.utc)

    def add(self,tool,args,data=None,status='succeeded',step='child',actor='dev'):
        request=ToolRequest('task',step,str(len(self.records)),actor,tool,args)
        record=ToolRecord(request,ToolResult('task',request.action_id,status,data or {}),self.now,self.now)
        self.records.append(record);return record

    def browser(self,status='passed',*,cases=None,version='v1',step='child',app='app',actor='dev',manifest=None):
        cases=deepcopy(plan() if cases is None else cases)
        report={'status':status,'cases':[{'name':c['name'],'status':status,'assertions':1 if status=='passed' else 0,'criterion_ids':c.get('criterion_ids',[])} for c in cases]}
        return self.add('test_browser',dict(app_id=app,cases=cases),dict(browser=report,code_version=version,source_manifest=manifest or {}),'succeeded' if status=='passed' else 'failed',step,actor)

    def run_view(self):
        root=Subtask('root','task',None,'user','lead','goal',(),'completed')
        child=replace(root,subtask_id='child',parent_subtask_id='root',assignee_id='dev')
        return TaskRun('task','goal','completed',self.now,self.now,self.now,0,(),(root,child),tuple(self.records),(),'done',None,(),(),())

    def verdict(self):return subtasks(self.run_view())[0]['status']

    def test_corrected_selector_replaces_old_failed_case_without_deleting_history(self):
        old=self.browser('failed',cases=plan('#ambiguous'))
        self.browser(cases=plan('#specific'))
        before=deepcopy([asdict(r) for r in self.records])
        self.assertEqual(self.verdict(),'passed')
        self.assertEqual(browser_evidence(self.run_view())[2],[])
        self.assertEqual([asdict(r) for r in self.records],before)
        self.assertEqual(old.result.status,'failed')

    def test_unrelated_requirement_or_weaker_outcome_does_not_erase_failure(self):
        for cases in (plan(criterion='unrelated'),plan(value='different outcome'),[],[{'name':'title','criterion_ids':['booking'],'steps':[{'action':'assert_text','selector':'h1','value':'title'}]}]):
            with self.subTest(cases=cases):
                self.records=[];self.browser('failed');self.browser(cases=cases)
                self.assertEqual(self.verdict(),'failed')

    def test_other_application_step_or_agent_cannot_cover_old_failure(self):
        for kwargs in ({'app':'other'},{'step':'other'},{'actor':'other'}):
            with self.subTest(kwargs=kwargs):
                self.records=[];self.browser('failed');self.browser(**kwargs)
                self.assertEqual(self.verdict(),'failed')

    def test_new_failure_is_not_hidden_by_earlier_success(self):
        self.browser();self.browser('failed',cases=plan('#wrong'))
        self.assertEqual(self.verdict(),'failed')

    def test_rejected_malformed_cases_do_not_break_later_valid_evidence(self):
        self.add('test_browser',dict(app_id='app',cases=[42]),dict(error_kind='invalid_arguments'),status='denied')
        self.browser()
        self.assertEqual(self.verdict(),'passed')

    def test_edit_after_pass_requires_retest(self):
        first='print(1)';manifest={SCRIPT:sha256(first.encode()).hexdigest()}
        self.add('create_file',dict(path=SCRIPT,text=first))
        self.browser(manifest=manifest)
        self.add('update_file',dict(path=SCRIPT,text='print(2)'))
        self.assertEqual(self.verdict(),'unverified')

    def test_new_version_pass_with_same_coverage_resolves_old_version_failure(self):
        self.add('create_file',dict(path=SCRIPT,text='v1'))
        self.browser('failed',manifest={SCRIPT:sha256(b'v1').hexdigest()})
        self.add('update_file',dict(path=SCRIPT,text='v2'))
        self.browser(version='v2',manifest={SCRIPT:sha256(b'v2').hexdigest()})
        self.assertEqual(self.verdict(),'passed')

    def test_new_version_unrelated_pass_does_not_count_as_complete(self):
        self.add('create_file',dict(path=SCRIPT,text='v1'))
        self.browser('failed',manifest={SCRIPT:sha256(b'v1').hexdigest()})
        self.add('update_file',dict(path=SCRIPT,text='v2'))
        self.browser(version='v2',manifest={SCRIPT:sha256(b'v2').hexdigest()},cases=plan(criterion='other'))
        self.assertEqual(self.verdict(),'unverified')

    def test_restarting_same_app_on_new_version_invalidates_old_pass(self):
        self.add('start_app',dict(app_id='app',script=SCRIPT),dict(code_version='v1'))
        self.browser(version='v1')
        self.add('start_app',dict(app_id='app',script=SCRIPT),dict(code_version='v2'))
        self.assertEqual(self.verdict(),'unverified')

    def test_continuation_without_start_record_still_requires_current_version_coverage(self):
        self.browser(version='v1')
        self.browser(version='v2',cases=plan(criterion='other'))
        self.assertEqual(self.verdict(),'unverified')

    def test_start_manifest_resolves_historical_copy_without_false_staleness(self):
        copied=self.add('reuse_artifact',dict(artifact_id='old-task-artifact',path=SCRIPT))
        self.records[-1]=replace(copied,result=replace(copied.result,artifacts=(ArtifactRef('copy','dev',SCRIPT,'text/x-python'),)))
        manifest={SCRIPT:sha256(b'existing application').hexdigest()}
        self.add('start_app',dict(app_id='app',script=SCRIPT),dict(code_version='v1',source_manifest=manifest))
        self.browser(manifest=manifest)
        self.assertEqual(self.verdict(),'passed')

    def test_fixed_full_test_path_supersedes_short_path_failure(self):
        self.add('test_script',dict(script=SCRIPT,test_file='test_app.py'),status='failed')
        self.add('test_script',dict(script=SCRIPT,test_file=TEST),dict(tests_run=17,tests_passed=17,tests_failed=0,tests_errors=0))
        self.assertEqual(self.verdict(),'passed')

    def test_different_test_file_or_run_script_report_does_not_count_as_retest(self):
        self.add('test_script',dict(script=SCRIPT,test_file=TEST),status='failed')
        self.add('test_script',dict(script=SCRIPT,test_file='tasks/current/other_test.py'),dict(tests_run=1,tests_passed=1,tests_failed=0,tests_errors=0))
        self.add('run_script',dict(script='run_tests.py',path=SCRIPT),dict(exit_code=0,stdout='17 passed'))
        self.assertEqual(self.verdict(),'failed')

    def test_failed_old_batch_requires_all_executed_cases_to_be_retested(self):
        cases=plan()+[dict(name='cancel',criterion_ids=['cancel'],steps=[dict(action='click',selector='#cancel'),dict(action='assert_text',selector='#result',value='cancelled')])]
        self.browser('failed',cases=cases)
        self.browser(cases=plan())
        self.assertEqual(self.verdict(),'failed')
        self.browser(cases=cases)
        self.assertEqual(self.verdict(),'passed')


class StandardScriptPathTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.runner=Mock(spec=DockerRunner)
        self.runner.run.return_value=Execution(CommandResult(0,'','',False),metadata=dict(tests_run=1,tests_passed=1,tests_failed=0,tests_errors=0,tests_skipped=0,expected_failures=0,unexpected_successes=0))
        self.local=FileLocalTools(Path(self.temp.name),('dev',),runner=self.runner)
        for index,(path,text) in enumerate(((SCRIPT,'print(1)'),(TEST,'import unittest'))):
            self.local.execute(ToolRequest('task','child','create'+str(index),'dev','create_file',dict(path=path,text=text)))

    def test_short_missing_path_is_explained_before_execution(self):
        result=self.local.execute(ToolRequest('task','child','bad','dev','test_script',dict(script=SCRIPT,path=TEST,test_file='test_app.py')))
        self.assertEqual(result.status,'failed')
        self.assertIn('test_script.test_file',result.error)
        self.assertIn(TEST,result.error)
        self.runner.run.assert_not_called()

    def test_full_path_produces_trusted_counts_and_input_hashes(self):
        result=self.local.execute(ToolRequest('task','child','good','dev','test_script',dict(script=SCRIPT,path=TEST,test_file=TEST)))
        self.assertEqual(result.status,'succeeded',result)
        self.assertEqual(result.data['tests_passed'],1)
        self.assertEqual(result.data['source_manifest'][SCRIPT],sha256(b'print(1)').hexdigest())
        self.assertEqual(len(result.data['code_version']),64)
        self.runner.run.assert_called_once()


if __name__=='__main__':unittest.main()
