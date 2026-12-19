"""Browser policies, actual A/C publication and real persistent HTTP interaction."""
from dataclasses import replace
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from contracts import AgentSpec, CallTool, Delegate, Finish, Participant, RespondToDelegation, ToolRequest, ToolResult
from evaluation.metrics import collect_metrics
from tests import test_application_policy, test_runtime, test_sessions

CASES=[{'name':'初始化','criterion_ids':['0'],'steps':[{'action':'assert_text','selector':'#result','value':'ready'}]},
       {'name':'预约、查询和刷新','criterion_ids':['1'],'steps':[{'action':'fill','selector':'#name','value':'browser-check'},{'action':'click','selector':'#book'},{'action':'assert_text','selector':'#list','value':'browser-check:active'},{'action':'reload'},{'action':'assert_text','selector':'#list','value':'browser-check:active'}]},
       {'name':'取消','criterion_ids':['2'],'steps':[{'action':'click','selector':'#cancel'},{'action':'assert_text','selector':'#list','value':'browser-check:cancelled'}]}]

PAGE='''<!doctype html><meta charset="utf-8"><input id="name"><button id="book">Book</button><button id="cancel">Cancel</button><div id="list">Loading...</div><div id="result"></div><script>
async function show(){let rows=await(await fetch('/api/rows')).json();document.querySelector('#list').textContent=rows.map(r=>r.name+':'+r.status).join(',');document.querySelector('#result').textContent='ready';}
document.querySelector('#book').onclick=async()=>{await fetch('/api/book',{method:'POST',body:JSON.stringify({name:document.querySelector('#name').value})});await show();};
document.querySelector('#cancel').onclick=async()=>{await fetch('/api/cancel',{method:'POST',body:'{}'});await show();};show();
</script>'''
APP='''from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
import json,os
path=Path(os.environ['DATA_DIR'])/'records.json'
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def reply(self,content,kind):
        body=content.encode();self.send_response(200);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    def do_GET(self):
        if self.path=='/api/rows':self.reply(path.read_text() if path.exists() else '[]','application/json');return
        self.reply(PAGE,'text/html; charset=utf-8')
    def do_POST(self):
        value=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        rows=json.loads(path.read_text()) if path.exists() else []
        if self.path=='/api/book':rows.append({'name':value['name'],'status':'active'})
        elif self.path=='/api/cancel':
            for row in rows:row['status']='cancelled'
        path.write_text(json.dumps(rows));self.reply('{}','application/json')
ThreadingHTTPServer(('0.0.0.0',int(os.environ['PORT'])),Handler).serve_forever()
'''.replace("path=Path",'PAGE='+repr(PAGE)+'\npath=Path',1)


class BrowserBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.case=test_application_policy.ApplicationPolicyTests();self.case.setUp();self.addCleanup(self.case.doCleanups)
        self.w=self.case.w

    def test_formal_instance_disallows_interactive_cases(self):
        app=self.case.register()
        result=self.case.call('release','test_browser',app_id=app['runtime_app_id'],cases=json.dumps(CASES))
        self.assertEqual(result.status,'denied',result)
        self.assertIn('正式业务数据',result.error)

    def test_other_group_cannot_observe_formal_application(self):
        app=self.case.register()
        other=self.w.open_conversation('user','group',self.case.g.participants)
        self.case.task=self.w.start_task(other.conversation_id,'user','other','lead').task_id
        result=self.case.call('release','test_browser',app_id=app['runtime_app_id'],cases='[]')
        self.assertEqual(result.status,'denied',result)
        self.assertIn('不属于当前会话',result.error)

    def test_browser_action_is_journaled_and_not_replayed(self):
        run=self.w.runs[self.case.task]
        req=ToolRequest(self.case.task,run.root_id,'browser-once','lead','test_browser',{'app_id':'test','cases':json.dumps(CASES)})
        def status(request):return ToolResult(request.task_id,request.action_id,'succeeded',{'url':'http://127.0.0.1:1234/'})
        report={'status':'passed','cases':[{'name':'booking','status':'passed','assertions':1}]}
        with patch.object(self.w.local.delegate,'execute',side_effect=status),patch('evaluation.browser_checks.browser_check',return_value=report) as browser:
            first=self.w.local.execute(req);second=self.w.local.execute(req)
            self.assertEqual(first,second);self.assertEqual(first.status,'succeeded');browser.assert_called_once()
            changed=replace(req,arguments={'app_id':'other','cases':'[]'})
            self.assertEqual(self.w.local.execute(changed).status,'denied')

    def test_broken_standalone_html_cannot_be_finished_as_completed(self):
        case=test_runtime.RuntimeTests();case.setUp();self.addCleanup(case.doCleanups)
        def decide(ctx):
            if not ctx.tool_records:return CallTool('create_file',{'path':f'tasks/{ctx.task_id}/index.html','text':'<script>let a=;</script>'})
            ref=next(r.result.artifacts for r in ctx.tool_records if r.result.artifacts)
            return Finish('completed','ready',ref)
        w,group=case.workflow(decide);update=w.start_task(group,'user','page','lead')
        with patch('evaluation.browser_checks.browser_check',return_value={'status':'failed','syntax':[{'passed':False}]}):
            for _ in range(4):
                update=w.run_until_blocked(update.task_id,'user')
                if update.status=='waiting_for_user':break
        self.assertEqual(update.status,'waiting_for_user')
        self.assertTrue(any(r.request.tool_name=='html_readiness' and r.result.status=='failed' for r in w.get_run(update.task_id).tool_records))

    def test_new_evidence_fields_survive_session_restore(self):
        case=test_sessions.SessionTests();case.setUp();self.addCleanup(case.doCleanups)
        case.workflow.verification_overrides={'task':{'step':True}}
        case.workflow.web_artifact_checks={'artifact':{'status':'passed','cases':[]}}
        from workflow.sessions import save_session
        save_session(case.runtime);restored=case.load()
        self.assertEqual(restored.workflow.verification_overrides,case.workflow.verification_overrides)
        self.assertEqual(restored.workflow.web_artifact_checks,case.workflow.web_artifact_checks)


@unittest.skipUnless(os.environ.get('NLP_C_APP_TESTS')=='1','opt-in real Docker browser integration')
class BrowserDockerIntegrationTests(unittest.TestCase):
    def test_real_a_c_browser_and_formal_publication(self):
        from local_tools import create_services,DockerAppRunner
        from external_tools.service import RealExternalTools
        from workflow.engine import create_workflow
        from evaluation.service import RealEvaluator
        from types import SimpleNamespace
        runner=DockerAppRunner(startup_timeout_seconds=4);runner.image_id()
        with tempfile.TemporaryDirectory() as directory:
            services=create_services(directory,('lead','dev','release'),app_runner=runner)
            for agent in ('dev','release'):services.local_tools.workspace_for(agent).write_file('app.py',APP.encode())
            class Agents:
                def list_agents(self):return tuple(AgentSpec(x,x,()) for x in ('lead','dev','release'))
                def decide(self,ctx):
                    if ctx.active_subtask.status=='proposed':return RespondToDelegation(ctx.active_subtask.subtask_id,'accept')
                    if ctx.agent_id=='lead':
                        if not ctx.tool_records:return CallTool('register_application',{'name':'Browser fixture','publisher_id':'release'})
                        children=[s for s in ctx.subtasks if s.parent_subtask_id==ctx.active_subtask.subtask_id]
                        if not children:return Delegate('dev','test browser')
                        if not any(s.assignee_id=='release' for s in children):return Delegate('release','publish')
                        return Finish('completed',next(iter(w.applications.values()))['url'])
                    if ctx.agent_id=='dev':
                        if not ctx.tool_records:return CallTool('start_app',{'app_id':'browser-fixture','script':'app.py','purpose':'test'})
                        if not any(r.request.tool_name=='test_browser' for r in ctx.tool_records):return CallTool('test_browser',{'app_id':'browser-fixture','cases':json.dumps(CASES)})
                        last=ctx.tool_records[-1].result
                        return Finish('completed' if last.status=='succeeded' else 'failed','actual browser checked')
                    if not any(r.request.tool_name=='start_app' for r in ctx.tool_records):return CallTool('start_app',{'app_id':next(iter(w.applications.values()))['runtime_app_id'],'script':'app.py'})
                    return Finish('completed','started; interaction belongs to test instance')
            w=create_workflow(Agents(),services.local_tools,services.memory,RealExternalTools())
            group=w.open_conversation('user','group',tuple([Participant('user','human')]+[Participant(x,'agent') for x in ('lead','dev','release')]))
            task=w.start_task(group.conversation_id,'user','browser fixture','lead').task_id
            w.acceptance[task]=[dict(description=name,rule='manual',expected=None) for name in ('initialize','book/query/refresh','cancel')]
            try:
                for _ in range(15):
                    update=w.run_until_blocked(task,'user')
                    if update.status in {'completed','failed','partial','waiting_for_user'}:break
                run=w.get_run(task)
                self.assertEqual(update.status,'completed',run)
                browser=[r for r in run.tool_records if r.request.tool_name=='test_browser'][-1].result
                self.assertEqual(browser.status,'succeeded',browser)
                self.assertEqual(len(browser.data['browser']['cases']),3)
                app=next(iter(w.applications.values()))
                self.assertEqual(app['web_check']['status'],'passed',app)
                self.assertTrue(any(r.request.tool_name=='web_readiness' for r in run.tool_records))
                # Real browser writes belong only to the independent test data volume.
                def rows(url):
                    p=urlsplit(url);c=http.client.HTTPConnection(p.hostname,p.port,timeout=3)
                    try:c.request('GET','/api/rows');return json.loads(c.getresponse().read())
                    finally:c.close()
                test_url=next(r.result.data['url'] for r in run.tool_records if r.request.tool_name=='start_app' and r.request.agent_id=='dev')
                self.assertEqual(rows(test_url),[{'name':'browser-check','status':'cancelled'}])
                self.assertEqual(rows(app['url']),[])
                rt=SimpleNamespace(workflow=w,evaluator=RealEvaluator(),services=services,root=Path(directory))
                metrics=collect_metrics(rt,task)
                self.assertEqual(metrics['goal_status'],'passed',metrics)
                self.assertEqual((metrics['subtasks_passed'],metrics['subtasks_total']),(2,2))
                publisher=next(row for row in metrics['subtask_checks'] if row['agent_id']=='release')
                self.assertTrue(any(c['kind']=='deployment' and c['status']=='passed' for c in publisher['checks']))
            finally:
                # Delete only resources registered in this test's private database.
                with services.local_tools._storage.transaction() as db:owned=[dict(r) for r in db.execute('SELECT * FROM applications')]
                for row in owned:
                    names=runner.names(row['resource_id'])
                    for kind,role in (('container','container'),('network','network'),('volume','bundle'),('volume','data')):
                        subprocess.run(['docker',kind,'rm',*(['--force'] if kind=='container' else []),names[role]],capture_output=True,timeout=15)


if __name__=='__main__':unittest.main()
