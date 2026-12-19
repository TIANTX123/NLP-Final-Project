"""Read-only metrics UI: automatic checks without manual acceptance or extra calls."""
from dataclasses import replace
from datetime import datetime,timezone
from pathlib import Path
import json
import unittest

from agents.roles import RoleConfig,ScenarioPack
from contracts import Finish,ToolRecord,ToolRequest,ToolResult
from evaluation.service import RealEvaluator
from evaluation.metrics import collect_metrics
from streamlit.testing.v1 import AppTest
from tests import test_runtime
from workflow.bootstrap import Runtime


class MetricsFormTests(unittest.TestCase):
    def test_metrics_have_no_manual_verdict_controls_or_model_calls(self):
        case=test_runtime.RuntimeTests();case.setUp();self.addCleanup(case.doCleanups)
        workflow,group=case.workflow(lambda ctx:Finish('completed','done'))
        task=workflow.start_task(group,'user','goal','lead').task_id
        workflow.run_until_blocked(task,'user');run=workflow.runs[task]
        root=run.steps[run.root_id]
        run.steps['child']=replace(root,subtask_id='child',parent_subtask_id=root.subtask_id,goal='generated page',assignee_id='writer',status='completed')
        request=ToolRequest(task,run.root_id,'observation','lead','web_readiness',{'app_id':'local-test'})
        now=datetime.now(timezone.utc)
        run.operations.append(ToolRecord(request,ToolResult(task,'observation','unknown',{'browser':{'status':'unverified','reason':'browser unavailable'}}),now,now))
        workflow.acceptance[task]=[dict(description='User checked booking',rule='manual',expected=None)]
        pack=ScenarioPack.from_roles(tuple(RoleConfig(x,x,'role') for x in ('lead','writer','reviewer')),coordinator_id='lead')
        runtime=Runtime(Path(case.temp.name),pack,workflow.agents,case.services,workflow,RealEvaluator(),group,{})
        source='''import streamlit as st
from streamlit_app import show_metrics
rt=st.session_state.runtime
show_metrics(rt,rt.workflow.get_run(st.session_state.task))
'''
        app=AppTest.from_string(source,default_timeout=20)
        app.session_state.runtime=runtime;app.session_state.task=task;app.session_state.deliveries={}
        workflow.verification_overrides[task]={'child':True}
        from unittest.mock import patch
        with patch('agents.llm_client.DeepSeekClient.chat',side_effect=AssertionError('No extra model request')), patch('evaluation.browser_checks.browser_check',side_effect=AssertionError('No browser rerun')), patch.object(workflow,'run_until_blocked',side_effect=AssertionError('No task replay')):
            app.run();self.assertFalse(app.exception)
            self.assertEqual(len(app.selectbox),0)
            self.assertFalse(any(b.label=='保存验收结果' for b in app.button))
            self.assertTrue(any(m.label=='执行时间' for m in app.metric))
            self.assertTrue(any('程序核查通过率' in m.value and '无程序核查' in m.value for m in app.markdown))
            self.assertTrue(any(b.label=='评估质量' for b in app.button))
            app.run();self.assertFalse(app.exception)
            report=collect_metrics(runtime,task)
        self.assertEqual(report['subtasks_passed'],0)
        self.assertEqual(report['assessment_method'],'local_rules')
        self.assertEqual(report['goal_status'],'unverified')
        self.assertEqual(workflow.verification_overrides[task],{'child':True})
        self.assertTrue(any(c['status']=='unverified' and c['description']=='实际网页检查' for c in report['checks']))

    def test_quality_review_runs_only_on_request_and_is_stored(self):
        # 质量评审只在点击时运行并落盘；重新评估覆盖记录；刷新页面不重复调用。
        case=test_runtime.RuntimeTests();case.setUp();self.addCleanup(case.doCleanups)
        workflow,group=case.workflow(lambda ctx:Finish('completed','done'))
        task=workflow.start_task(group,'user','goal','lead').task_id
        workflow.run_until_blocked(task,'user')
        calls=[]
        def judge(goal,user_inputs,artifacts,expected):
            calls.append(goal)
            if len(calls)==1:return True,'成稿与目标相符'
            if len(calls)==2:return False,'风险结论缺少依据'
            raise RuntimeError('模拟评审器故障')
        pack=ScenarioPack.from_roles(tuple(RoleConfig(x,x,'role') for x in ('lead','writer','reviewer')),coordinator_id='lead')
        runtime=Runtime(Path(case.temp.name),pack,workflow.agents,case.services,workflow,RealEvaluator(judge=judge),group,{})
        source='''import streamlit as st
from streamlit_app import show_metrics
rt=st.session_state.runtime
show_metrics(rt,rt.workflow.get_run(st.session_state.task))
'''
        app=AppTest.from_string(source,default_timeout=20)
        app.session_state.runtime=runtime;app.session_state.task=task;app.session_state.deliveries={}
        app.run();self.assertFalse(app.exception)
        self.assertEqual(calls,[])  # 只展示，不自动调用模型
        self.assertTrue(any(m.value=='**质量评估（LLM）**' for m in app.markdown))
        next(b for b in app.button if b.label=='评估质量').click().run()
        self.assertFalse(app.exception)
        self.assertEqual(calls,['goal'])  # 点击后只评审一次
        path=Path(case.temp.name)/'tasks'/task/'quality.json'
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['status'],'passed')
        self.assertTrue(any('>通过</span>' in m.value for m in app.markdown))
        app.run();self.assertFalse(app.exception)
        self.assertEqual(calls,['goal'])  # 刷新页面读落盘记录，不重复评审
        next(b for b in app.button if b.label=='重新评估').click().run()
        self.assertFalse(app.exception)
        self.assertEqual(calls,['goal','goal'])  # 重新评估才再调用一次
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['status'],'failed')  # 落盘记录被覆盖
        self.assertTrue(any('>未通过</span>' in m.value for m in app.markdown))
        next(b for b in app.button if b.label=='重新评估').click().run()
        self.assertFalse(app.exception)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['status'],'unavailable')  # 评审器故障不外抛
        self.assertTrue(any('>评估未完成</span>' in m.value for m in app.markdown))

    def test_inconclusive_check_stays_in_panel_rate(self):
        # 跑过核查但没有得出结论的子任务留在分母：不被剔出比例，也不标成“无程序核查”。
        from unittest.mock import patch
        case=test_runtime.RuntimeTests();case.setUp();self.addCleanup(case.doCleanups)
        workflow,group=case.workflow(lambda ctx:Finish('completed','done'))
        task=workflow.start_task(group,'user','goal','lead').task_id
        workflow.run_until_blocked(task,'user');run=workflow.runs[task]
        root=run.steps[run.root_id]
        for name,agent in (('dev','writer'),('rel','reviewer')):
            run.steps[name]=replace(root,subtask_id=name,parent_subtask_id=run.root_id,goal='子任务',assignee_id=agent,status='completed')
        now=datetime.now(timezone.utc)
        run.operations.append(ToolRecord(
            ToolRequest(task,'dev','test','writer','test_script',{'test_file':'t.py'}),
            ToolResult(task,'test','succeeded',{'tests_run':3,'tests_passed':3,'tests_failed':0,'tests_errors':0}),now,now))
        run.operations.append(ToolRecord(
            ToolRequest(task,'rel','ready','reviewer','web_readiness',{'app_id':'local-test'}),
            ToolResult(task,'ready','succeeded',{'browser':{'status':'unverified','reason':'browser unavailable'}}),now,now))
        pack=ScenarioPack.from_roles(tuple(RoleConfig(x,x,'role') for x in ('lead','writer','reviewer')),coordinator_id='lead')
        runtime=Runtime(Path(case.temp.name),pack,workflow.agents,case.services,workflow,RealEvaluator(),group,{})
        source='''import streamlit as st
from streamlit_app import show_metrics
rt=st.session_state.runtime
show_metrics(rt,rt.workflow.get_run(st.session_state.task))
'''
        app=AppTest.from_string(source,default_timeout=20)
        app.session_state.runtime=runtime;app.session_state.task=task;app.session_state.deliveries={}
        with patch('agents.llm_client.DeepSeekClient.chat',side_effect=AssertionError('No extra model request')):
            app.run();self.assertFalse(app.exception)
        self.assertTrue(any(m.value=='**程序核查通过率**：1/2（50%）' for m in app.markdown))
        self.assertFalse(any('无程序核查' in m.value for m in app.markdown))



if __name__=='__main__':unittest.main()
