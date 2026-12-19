"""Real browser regression for the broken-JS incident and truthful metrics."""
from dataclasses import replace
import json
import unittest
from unittest.mock import patch
from evaluation.browser_checks import browser_check,validate_cases
from evaluation.metrics import collect_metrics
from contracts import Finish,ToolRequest,ToolResult,ToolRecord
from tests import test_v2

HTML='''<!doctype html><html><body><input id="name"><button id="book">预约</button><button id="cancel">取消</button><div id="list"></div><div id="result"></div><script>
let records=[]; document.querySelector('#book').onclick=()=>{records.push(document.querySelector('#name').value);document.querySelector('#list').textContent=records.join(',');document.querySelector('#result').textContent='预约成功';};
document.querySelector('#cancel').onclick=()=>{records=[];document.querySelector('#list').textContent='';document.querySelector('#result').textContent='取消成功';};
</script></body></html>'''
CASES=[{'name':'预约和查询','criterion_ids':['0'],'steps':[{'action':'fill','selector':'#name','value':'browser-check'},{'action':'click','selector':'#book'},{'action':'assert_text','selector':'#list','value':'browser-check'},{'action':'assert_text','selector':'#result','value':'预约成功'}]},
       {'name':'取消','criterion_ids':['1'],'steps':[{'action':'click','selector':'#cancel'},{'action':'assert_text','selector':'#result','value':'取消成功'}]}]

class BrowserChecksTests(unittest.TestCase):
    def test_bad_delivered_javascript_blocks_execution(self):
        report=browser_check(html="<p>加载中...</p><script>window.prompt('cancel\nname');</script>")
        self.assertEqual(report['status'],'failed',report)
        self.assertTrue(any(not c['passed'] for c in report['syntax']))
        self.assertTrue(report['page_errors'])

    def test_actual_browser_booking_and_cancel_assertions(self):
        report=browser_check(html=HTML,cases=CASES)
        self.assertEqual(report['status'],'passed',report)
        self.assertEqual([c['status'] for c in report['cases']],['passed','passed'])
        self.assertGreater(report['cases'][0]['assertions'],0)

    def test_failed_assertion_and_arbitrary_script_not_accepted(self):
        with self.assertRaises(ValueError):validate_cases([{'name':'fake','steps':[{'action':'click','selector':'#book'}]}])
        with self.assertRaises(ValueError):validate_cases([{'name':'script','steps':[{'action':'evaluate','selector':'body','value':'alert(1)'}]}])
        report=browser_check(html=HTML,cases=[{'name':'wrong','steps':[{'action':'assert_text','selector':'#result','value':'not-present'}]}])
        self.assertEqual(report['status'],'failed',report)

    def test_unavailable_browser_is_unverified_not_passed(self):
        with patch('evaluation.browser_checks.communicate_bounded',return_value=(1,b'',b'',False,False)):
            self.assertEqual(browser_check(html=HTML)['status'],'unverified')


class MetricsEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.fixture=test_v2.V2MetricsTests();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.rt=self.fixture.make_runtime(lambda ctx:Finish('completed','done'))
        update=self.rt.workflow.start_task(self.rt.group_id,'user','goal','lead')
        self.task=update.task_id
        self.rt.workflow.run_until_blocked(self.task,'user')
        self.run=self.rt.workflow.runs[self.task]
        root=self.run.steps[self.run.root_id]
        self.run.steps['child']=replace(root,subtask_id='child',parent_subtask_id=root.subtask_id,assignee_id='writer',status='completed')

    def record(self,name,data,status='succeeded',cases='same'):
        from datetime import datetime,timezone
        now=datetime.now(timezone.utc)
        req=ToolRequest(self.task,'child',str(len(self.run.operations)),'writer',name,{'app_id':'test','cases':cases})
        self.run.operations.append(ToolRecord(req,ToolResult(self.task,req.action_id,status,data),now,now))

    def test_completion_message_alone_is_unverified(self):
        report=collect_metrics(self.rt,self.task)
        self.assertEqual(report['subtasks_executed'],1)
        self.assertEqual(report['subtasks_passed'],0)

    def test_browser_evidence_counts_and_failed_web_prevents_goal_pass(self):
        self.rt.workflow.acceptance[self.task]=[{'description':'预约','rule':'manual','expected':None}]
        self.record('test_browser',{'browser':{'status':'passed','cases':[{'status':'passed','assertions':1,'criterion_ids':['0']}]}})
        report=collect_metrics(self.rt,self.task)
        self.assertEqual(report['subtasks_passed'],1)
        self.assertEqual(report['goal_status'],'passed')
        self.record('web_readiness',{'browser':{'status':'failed','page_errors':['SyntaxError']}},'failed')
        report=collect_metrics(self.rt,self.task)
        self.assertEqual(report['goal_status'],'failed')

    def test_observation_cannot_erase_failed_interaction(self):
        self.record('test_browser',{'browser':{'status':'failed','cases':[{'status':'failed','assertions':0}]}},'failed',cases='assertion')
        self.record('test_browser',{'browser':{'status':'passed','cases':[]}},cases='[]')
        self.assertEqual(collect_metrics(self.rt,self.task)['goal_status'],'failed')

if __name__=='__main__':unittest.main()
