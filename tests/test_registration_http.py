"""Regressions for first-registration refusal and expected business HTTP errors."""
from dataclasses import replace
from datetime import datetime,timezone
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import threading
import unittest

from contracts import HumanReply,HumanRequest,ToolRequest,ToolRecord
from evaluation.browser_checks import browser_check,validate_cases
from tests import test_application_policy

PAGE='''<!doctype html><div id="message">ready</div><button id="conflict">Conflict</button><button id="broken">Broken</button><script>
async function call(path){let r=await fetch(path,{method:'POST'});document.querySelector('#message').textContent=(await r.json()).message;}
document.querySelector('#conflict').onclick=()=>call('/api/bookings');
document.querySelector('#broken').onclick=()=>call('/api/broken');
</script>'''


def negative_case(*,expected=True):
    steps=[{'action':'click','selector':'#conflict'},{'action':'assert_text','selector':'#message','value':'already booked'}]
    if expected:steps.append({'action':'assert_response','path':'/api/bookings','method':'POST','status':409})
    return {'name':'overlapping booking is rejected','steps':steps}


class FirstRegistrationTests(unittest.TestCase):
    def setUp(self):
        self.case=test_application_policy.ApplicationPolicyTests();self.case.setUp();self.addCleanup(self.case.doCleanups)
        self.w=self.case.w;self.run=self.w.runs[self.case.task]
        self.w.application_tasks[self.case.task]={'mode':'none','application_id':None}

    def test_first_explicit_registration_recovers_intake_none(self):
        app=self.case.register()
        self.assertEqual(self.w.application_tasks[self.case.task]['application_id'],app['application_id'])
        self.assertEqual(self.case.call('lead','register_application',name='duplicate',publisher_id='release').status,'denied')

    def test_current_task_test_instances_do_not_block_first_registration(self):
        request=ToolRequest(self.case.task,self.run.root_id,'test-start','lead','start_app',{'app_id':'test-only','script':'app.py','purpose':'test'})
        result=self.w.local.execute(request);self.assertEqual(result.status,'succeeded')
        now=datetime.now(timezone.utc);self.run.operations.append(ToolRecord(request,result,now,now))
        self.case.register()

    def test_old_unregistered_data_is_not_silently_replaced(self):
        request=ToolRequest('older-task','older-step','old-start','release','start_app',{'app_id':'old-data','script':'app.py'})
        self.assertEqual(self.case.services.local_tools.execute(request).status,'succeeded')
        self.assertEqual(self.case.call('lead','register_application',name='Booking',publisher_id='release').status,'denied')

    def test_existing_registry_still_requires_explicit_new_target(self):
        self.case.register()
        self.case.task=self.w.start_task(self.case.g.conversation_id,'user','ambiguous continuation','lead').task_id
        self.assertEqual(self.case.call('lead','register_application',name='Second',publisher_id='release').status,'denied')

    def test_exact_real_approval_allows_new_without_reusing_old_data(self):
        old=self.case.register()
        self.case.task=self.w.start_task(self.case.g.conversation_id,'user','second application','lead').task_id
        run=self.w.runs[self.case.task]
        request=ToolRequest(self.case.task,run.root_id,'approved-new','lead','register_application',{'name':'Second','publisher_id':'release'})
        q=HumanRequest(self.case.task,run.root_id,'q',self.case.g.conversation_id,'user','approval','new app','other-action')
        reply=HumanReply(self.case.task,'q',self.case.g.conversation_id,'user','approve')
        run.replies.append((q,reply))
        self.assertEqual(self.w.local.execute(request).status,'denied')
        run.replies.append((replace(q,action_id=request.action_id),reply))
        result=self.w.local.execute(request)
        self.assertEqual(result.status,'succeeded',result)
        self.assertNotEqual(result.data['runtime_app_id'],old['runtime_app_id'])
        self.assertEqual(self.w.applications[old['application_id']]['runtime_app_id'],old['runtime_app_id'])


class ExpectedHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                data=PAGE.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
            def do_POST(self):
                status=500 if self.path=='/api/broken' else 409
                data=json.dumps({'message':'broken server' if status==500 else 'already booked'}).encode()
                self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
        cls.url=f'http://127.0.0.1:{cls.server.server_port}/'

    @classmethod
    def tearDownClass(cls):cls.server.shutdown();cls.server.server_close();cls.thread.join()

    def test_expected_409_and_visible_message_pass(self):
        result=browser_check(url=self.url,cases=[negative_case()])
        self.assertEqual(result['status'],'passed',result)
        self.assertEqual(result['request_errors'],[])
        self.assertTrue(result['expected_responses'][0]['expected'])
        self.assertEqual(result['cases'][0]['assertions'],2)

    def test_undeclared_409_stays_failed(self):
        result=browser_check(url=self.url,cases=[negative_case(expected=False)])
        self.assertEqual(result['status'],'failed',result)
        self.assertEqual(result['cases'][0]['status'],'passed')

    def test_expected_response_cannot_cover_a_later_unexpected_response(self):
        result=browser_check(url=self.url,cases=[negative_case(),negative_case(expected=False)])
        self.assertEqual(result['status'],'failed',result)
        self.assertTrue(result['expected_responses'][0]['expected'])
        self.assertEqual(len(result['request_errors']),1)
        self.assertFalse(result['request_errors'][0].get('expected',False))

    def test_wrong_response_path_does_not_pass(self):
        case=negative_case();case['steps'][-1]['path']='/api/other'
        result=browser_check(url=self.url,cases=[case])
        self.assertEqual(result['status'],'failed',result)
        self.assertFalse(result['request_errors'][0].get('expected',False))

    def test_failed_page_assertion_does_not_excuse_http_error(self):
        case=negative_case();case['steps']=[case['steps'][0],case['steps'][2],{'action':'assert_text','selector':'#message','value':'wrong message'}]
        result=browser_check(url=self.url,cases=[case])
        self.assertEqual(result['status'],'failed',result)
        self.assertFalse(result['request_errors'][0].get('expected',False))

    def test_server_failure_is_never_whitelisted(self):
        case={'name':'broken','steps':[{'action':'click','selector':'#broken'},{'action':'assert_text','selector':'#message','value':'broken server'}]}
        self.assertEqual(browser_check(url=self.url,cases=[case])['status'],'failed')
        case['steps'].append({'action':'assert_response','path':'/api/broken','method':'POST','status':500})
        with self.assertRaises(ValueError):validate_cases([case])

    def test_status_alone_is_not_sufficient(self):
        case=negative_case();case['steps']=[case['steps'][-1]]
        with self.assertRaises(ValueError):validate_cases([case])


if __name__=='__main__':unittest.main()
