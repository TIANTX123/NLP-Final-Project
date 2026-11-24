"""Browser-rule regressions: array compatibility, fixed page starts, evidence and task boundaries."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agents.parse import parse_decision
from agents.service import validate_arguments_against_schema, DecisionValidationError
from contracts import CallTool, Finish, ToolRecord, ToolRequest, ToolResult
from evaluation.browser_checks import browser_check, cases_schema, normalize_cases, validate_cases
from evaluation.metrics import collect_metrics
from tests import test_application_policy, test_runtime

CASES=[{'name':'标题','steps':[{'action':'assert_count','selector':'h1','value':1}]}]


class BrowserParameterTests(unittest.TestCase):
    def test_native_and_legacy_cases_match_without_mutation(self):
        original=deepcopy(CASES)
        self.assertEqual(normalize_cases(CASES),normalize_cases(json.dumps(CASES)))
        self.assertEqual(CASES,original)
        for empty in ([], '[]', ()):
            self.assertEqual(normalize_cases(empty),[])

    def test_union_schema_and_decision_parser_accept_both_forms(self):
        schema={'properties':{'cases':cases_schema()},'required':['cases']}
        for value in (CASES,json.dumps(CASES)):
            validate_arguments_against_schema({'cases':value},schema)
            decision=parse_decision(json.dumps(dict(action='call_tool',name='test_browser',arguments={'app_id':'test','cases':value})))
            self.assertEqual(decision.arguments['cases'],value)
        for value in (1,True,{},None):
            with self.subTest(value=value),self.assertRaises(DecisionValidationError):
                validate_arguments_against_schema({'cases':value},schema)

    def test_parameter_errors_identify_case_step_and_field(self):
        cases=deepcopy(CASES);cases[0]['steps'].append({'action':'assert_count','selector':'button','value':'1'})
        with self.assertRaisesRegex(ValueError,'第1条用例第2步.*整数value'):
            normalize_cases(cases)
        cases[0]['steps'][-1]['value']=True
        with self.assertRaises(ValueError):normalize_cases(cases)
        with self.assertRaisesRegex(ValueError,'第1行第'):
            normalize_cases('[{"name":')

    def test_existing_limits_and_negative_response_rules_remain(self):
        with self.assertRaisesRegex(ValueError,'最多8条'):validate_cases(CASES*9)
        with self.assertRaisesRegex(ValueError,'最多35个动作'):
            validate_cases([dict(name='large',steps=CASES[0]['steps']*36)])
        for step in ({'action':'evaluate','selector':'body'}, {'action':'assert_response','path':'/api/state','method':'POST','status':500}):
            with self.assertRaises(ValueError):validate_cases([dict(name='invalid',steps=[step,*CASES[0]['steps']])])
        with self.assertRaisesRegex(ValueError,'页面断言'):
            validate_cases([dict(name='response-only',steps=[dict(action='assert_response',path='/api/state',method='GET',status=200)])])

    def test_malformed_nested_types_are_reported_as_parameter_errors(self):
        for step in ({'action':[]},{'action':'assert_response','path':'/api/state','method':[],'status':400}):
            with self.assertRaisesRegex(ValueError,'第1条用例第1步'):
                validate_cases([dict(name='bad',steps=[step])])


class BrowserToolBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.fixture=test_application_policy.ApplicationPolicyTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.w=self.fixture.w

    def test_native_array_runs_through_workflow_validation_and_journal_once(self):
        spec=next(s for s in self.w.local.list_tools() if s.name=='test_browser')
        self.assertTrue(self.w._valid_arguments(spec.input_schema,{'app_id':'test','cases':CASES}))
        run=self.w.runs[self.fixture.task]
        request=ToolRequest(self.fixture.task,run.root_id,'native-browser','lead','test_browser',{'app_id':'test','cases':CASES})
        def status(req):return ToolResult(req.task_id,req.action_id,'succeeded',{'url':'http://127.0.0.1:1234/'})
        with patch.object(self.w.local.delegate,'execute',side_effect=status),patch('evaluation.browser_checks.browser_check',return_value={'status':'passed','cases':[{'status':'passed','assertions':1}]}) as browser:
            first=self.w.local.execute(request)
            self.assertEqual(first.status,'succeeded')
            self.assertEqual(self.w.local.execute(request),first)
            browser.assert_called_once_with(url='http://127.0.0.1:1234/',cases=CASES)

    def test_formal_observation_allowed_but_all_nonempty_cases_denied(self):
        app=self.fixture.register()
        def status(req):return ToolResult(req.task_id,req.action_id,'succeeded',{'url':'http://127.0.0.1:1234/'})
        with patch.object(self.w.local.delegate,'execute',side_effect=status),patch('evaluation.browser_checks.browser_check',return_value={'status':'passed','cases':[]}) as browser:
            for empty in ([], '[]'):
                result=self.fixture.call('release','test_browser',app_id=app['runtime_app_id'],cases=empty)
                self.assertEqual(result.status,'succeeded',result)
            for nonempty in (CASES,json.dumps(CASES)):
                result=self.fixture.call('release','test_browser',app_id=app['runtime_app_id'],cases=nonempty)
                self.assertEqual(result.status,'denied')
                self.assertEqual(result.data['error_kind'],'permission_denied')
                self.assertIn('包括只读断言',result.error)
            self.assertEqual(browser.call_count,2)

    def test_invalid_parameters_never_launch_browser(self):
        with patch('evaluation.browser_checks.browser_check',side_effect=AssertionError('must not launch')):
            result=self.fixture.call('lead','test_browser',app_id='test',cases=[{'name':'bad','steps':[dict(action='assert_count',selector='h1',value='1')]}])
        self.assertEqual(result.data['error_kind'],'invalid_arguments')
        self.assertIn('第1条用例第1步',result.error)

    def test_native_array_evidence_can_be_counted_and_legacy_retry_supersedes_same_plan(self):
        run=self.w.runs[self.fixture.task];root=run.steps[run.root_id]
        child=replace(root,subtask_id='child',parent_subtask_id=root.subtask_id,status='completed')
        run.steps['child']=child;run.status='completed'
        now=datetime.now(timezone.utc)
        for index,(cases,status) in enumerate(((CASES,'failed'),(json.dumps(CASES),'passed'))):
            req=ToolRequest(self.fixture.task,'child','evidence'+str(index),'lead','test_browser',{'app_id':'test','cases':cases})
            report={'browser':{'status':status,'cases':[{'status':status,'assertions':1}]}}
            run.operations.append(ToolRecord(req,ToolResult(req.task_id,req.action_id,'succeeded' if status=='passed' else 'failed',report),now,now))
        runtime=SimpleNamespace(root=Path(self.fixture.tmp.name),workflow=self.w,services=self.fixture.services)
        metrics=collect_metrics(runtime,self.fixture.task)
        self.assertEqual(metrics['subtasks_passed'],1)

    def test_plain_document_workflow_never_invokes_browser_or_app_start(self):
        fixture=test_runtime.RuntimeTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        def decide(ctx):
            if not ctx.tool_records:return CallTool('create_file',dict(path=f'tasks/{ctx.task_id}/report.md',text='普通文档成果。'))
            return Finish('completed','已交付文档',ctx.tool_records[0].result.artifacts)
        workflow,group=fixture.workflow(decide)
        with patch('evaluation.browser_checks.browser_check',side_effect=AssertionError('document must not need browser')):
            update=fixture.finish(workflow,workflow.start_task(group,'user','撰写文档','lead'))
        self.assertEqual(update.status,'completed')
        self.assertEqual([r.request.tool_name for r in workflow.runs[update.task_id].operations],['create_file'])


HOME='''<!doctype html><h1>首页</h1><a id="go" href="/detail">详情</a><button id="add">添加</button><div id="count"></div><div id="marker"></div><script>
async function render(){document.querySelector('#count').textContent='count='+(await(await fetch('/api/state')).json()).count;document.querySelector('#marker').textContent=localStorage.getItem('marker')||'empty';}
document.querySelector('#add').onclick=async()=>{await fetch('/api/state',{method:'POST'});localStorage.setItem('marker','retained');await render();};render();
</script>'''


class RealBrowserStartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.count=0
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def reply(self,text,kind,status=200):
                body=text.encode();self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
            def do_GET(self):
                if self.path=='/missing':self.reply('<h1>missing</h1>','text/html',404)
                elif self.path=='/api/state':self.reply(json.dumps({'count':cls.count}),'application/json')
                else:self.reply('<h1>详情</h1><button id="detail-only">详情按钮</button>' if self.path=='/detail' else HOME,'text/html; charset=utf-8')
            def do_POST(self):cls.count+=1;self.reply('{}','application/json')
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
        cls.url=f'http://127.0.0.1:{cls.server.server_port}/'

    @classmethod
    def tearDownClass(cls):cls.server.shutdown();cls.server.server_close();cls.thread.join(timeout=3)

    def test_each_case_starts_at_home_and_keeps_backend_and_browser_storage(self):
        type(self).count=0
        cases=[dict(name='创建记录后进入详情',steps=[dict(action='click',selector='#add'),dict(action='assert_text',selector='#count',value='count=1'),dict(action='click',selector='#go'),dict(action='assert_text',selector='h1',value='详情')]),
               dict(name='下一用例自动回首页',steps=[dict(action='assert_count',selector='#go',value=1),dict(action='assert_text',selector='#count',value='count=1'),dict(action='assert_text',selector='#marker',value='retained')])]
        result=browser_check(url=self.url,cases=cases)
        self.assertEqual(result['status'],'passed',result)
        self.assertEqual(len(result['cases']),2)
        self.assertEqual(type(self).count,1)

    def test_failure_reports_current_detail_page_and_exact_step(self):
        result=browser_check(url=self.url,cases=[dict(name='错误定位',steps=[dict(action='click',selector='#go'),dict(action='assert_count',selector='#go',value=1)])])
        self.assertEqual(result['status'],'failed',result)
        failure=result['failure']
        self.assertEqual((failure['case_index'],failure['step_index']),(1,2))
        self.assertTrue(failure['url'].endswith('/detail'))
        self.assertIn('详情',failure['body'])
        self.assertTrue(any(c['id']=='detail-only' for c in failure['controls']))
        self.assertEqual(failure['step']['selector'],'#go')

    def test_initial_http_failure_also_has_current_page_snapshot(self):
        result=browser_check(url=self.url+'missing')
        self.assertEqual(result['status'],'failed',result)
        self.assertEqual(result['failure']['phase'],'initial_load')
        self.assertIn('missing',result['failure']['body'])

    def test_script_failure_without_cases_has_page_check_snapshot(self):
        result=browser_check(html='<h1>diagnostic</h1><script>throw new Error("fixture error");</script>')
        self.assertEqual(result['status'],'failed',result)
        self.assertEqual(result['failure']['phase'],'page_check')
        self.assertIn('diagnostic',result['failure']['body'])


if __name__=='__main__':unittest.main()
