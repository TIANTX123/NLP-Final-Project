"""Application routing/authorization regressions; real C files with test Docker transport."""
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from contracts import AgentSpec, Finish, Participant, ToolRequest
from local_tools import DockerAppRunner, create_services
from workflow.engine import create_workflow
from workflow.applications import bind, delivery_error, catalog
from external_tools.service import RealExternalTools


class ApplicationPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.runner=Mock(spec=DockerAppRunner)
        self.runner.max_apps=8
        self.runner.image_id.return_value='sha256:'+'1'*64
        self.runner.container.return_value=None
        self.runner.start.return_value={'state':'running','url':'http://127.0.0.1:1234/','data_retained':True}
        self.runner.stop.return_value={'state':'stopped','url':None,'data_retained':True}
        self.services=create_services(self.tmp.name,('lead','dev','release'),app_runner=self.runner)
        class Agents:
            def list_agents(self):return tuple(AgentSpec(x,x,()) for x in ('lead','dev','release'))
            def decide(self,ctx):return Finish('completed','done')
        self.w=create_workflow(Agents(),self.services.local_tools,self.services.memory,RealExternalTools())
        self.g=self.w.open_conversation('user','group',tuple([Participant('user','human')]+[Participant(x,'agent') for x in ('lead','dev','release')]))
        self.task=self.w.start_task(self.g.conversation_id,'user','new app','lead').task_id
        self.action=0
        for agent in ('lead','dev','release'):
            self.services.local_tools.workspace_for(agent).write_file('app.py',b'print("fixture")')

    def call(self,agent,tool_name,**args):
        run=self.w.runs[self.task];root=run.steps[run.root_id]
        step=root if agent=='lead' else replace(root,subtask_id=agent,parent_subtask_id=root.subtask_id,assignee_id=agent,status='running')
        run.steps[step.subtask_id]=step
        self.action+=1
        return self.w.local.execute(ToolRequest(self.task,step.subtask_id,str(self.action),agent,tool_name,args))

    def register(self,name='Booking'):
        result=self.call('lead','register_application',name=name,publisher_id='release')
        self.assertEqual(result.status,'succeeded',result)
        return result.data

    def test_only_coordinator_registers_and_unique_publisher_starts(self):
        self.assertEqual(self.call('dev','register_application',name='Booking',publisher_id='release').status,'denied')
        app=self.register()
        self.assertEqual(self.call('dev','start_app',app_id=app['runtime_app_id'],script='app.py').status,'denied')
        self.assertEqual(self.call('release','start_app',app_id=app['runtime_app_id'],script='app.py').status,'succeeded')
        self.assertEqual(self.call('dev','start_app',app_id='duplicate',script='app.py').status,'denied')
        self.assertEqual(self.call('dev','start_app',app_id='test-only',script='app.py',purpose='test').status,'succeeded')
        self.assertEqual(self.call('release','start_app',app_id=app['runtime_app_id'],script='app.py',purpose='test').status,'denied')

    def test_update_reuses_identity_and_data_resource(self):
        app=self.register();key=app['application_id'];runtime_id=app['runtime_app_id']
        self.call('release','start_app',app_id=runtime_id,script='app.py')
        first=self.runner.start.call_args.args[0]['resource_id']
        self.task=self.w.start_task(self.g.conversation_id,'user','update Booking','lead').task_id
        bind(self.w,self.task,{'mode':'update','application_id':key})
        self.assertEqual(self.call('lead','register_application',name='Booking2',publisher_id='dev').status,'denied')
        self.assertEqual(self.call('release','stop_app',app_id=runtime_id).status,'succeeded')
        self.assertEqual(self.call('release','start_app',app_id=runtime_id,script='app.py').status,'succeeded')
        self.assertEqual(first,self.runner.start.call_args.args[0]['resource_id'])
        self.assertIsNone(delivery_error(self.w,self.w.runs[self.task],'http://127.0.0.1:1234/'))
        from contracts import ToolRecord,ToolResult
        from datetime import datetime,timezone
        now=datetime.now(timezone.utc)
        record=ToolRequest(self.task,self.w.runs[self.task].root_id,'test-url','dev','start_app',{'app_id':'test'})
        self.w.runs[self.task].operations.append(ToolRecord(record,ToolResult(self.task,'test-url','succeeded',{'url':'http://127.0.0.1:9999/'}),now,now))
        self.assertIsNotNone(delivery_error(self.w,self.w.runs[self.task],'http://127.0.0.1:9999/'))

    def test_new_application_and_other_group_cannot_retarget_existing(self):
        old=self.register()
        self.task=self.w.start_task(self.g.conversation_id,'user','Inventory','lead').task_id
        self.assertEqual(self.call('lead','register_application',name='Inventory',publisher_id='release').status,'denied')
        bind(self.w,self.task,{'mode':'new'})
        new=self.register('Inventory')
        self.assertNotEqual(old['runtime_app_id'],new['runtime_app_id'])
        self.assertEqual(self.call('release','start_app',app_id=old['runtime_app_id'],script='app.py').status,'denied')
        other=self.w.open_conversation('user','group',self.g.participants)
        self.task=self.w.start_task(other.conversation_id,'user','other','lead').task_id
        with self.assertRaises(ValueError):bind(self.w,self.task,{'mode':'update','application_id':old['application_id']})

    def test_legacy_adoption_requires_actual_approval_and_preserves_id(self):
        # Existing C instance: registration never restarts it or mutates its data.
        self.services.local_tools.execute(ToolRequest(self.task,'old','legacy','release','start_app',{'app_id':'legacy','script':'app.py'}))
        before=self.runner.start.call_count
        req=ToolRequest(self.task,self.w.runs[self.task].root_id,'adopt','lead','register_application',{'name':'Old','publisher_id':'release','existing_app_id':'legacy'})
        self.assertEqual(self.w.local.execute(req).status,'denied')
        from contracts import HumanRequest, HumanReply
        q=HumanRequest(self.task,req.subtask_id,'question',self.g.conversation_id,'user','approval','adopt','adopt')
        self.w.runs[self.task].replies.append((q,HumanReply(self.task,'question',self.g.conversation_id,'user','approve')))
        result=self.w.local.execute(req)
        self.assertEqual(result.status,'succeeded',result)
        self.assertEqual(result.data['runtime_app_id'],'legacy')
        self.assertEqual(self.runner.start.call_count,before)

    def test_registration_idempotency_and_no_success_before_start(self):
        run=self.w.runs[self.task]
        req=ToolRequest(self.task,run.root_id,'same','lead','register_application',{'name':'App','publisher_id':'release'})
        first=self.w.local.execute(req);second=self.w.local.execute(req)
        self.assertEqual(first,second)
        self.assertEqual(len(self.w.applications),1)
        self.assertIsNotNone(delivery_error(self.w,run,'done'))

    def test_session_restores_registry_and_publisher(self):
        from workflow.bootstrap import build_runtime
        from workflow.sessions import save_session,load_session
        from agents.roles import RoleConfig,ScenarioPack
        from agents.llm_client import DeepSeekClient
        app=self.register()
        self.call('release','start_app',app_id=app['runtime_app_id'],script='app.py')
        pack=ScenarioPack.from_roles(tuple(RoleConfig(k,k,'role') for k in ('lead','dev','release')),coordinator_id='lead')
        with patch('workflow.bootstrap.assemble_services',return_value=(self.services,RealExternalTools(),{})), patch.object(DeepSeekClient,'from_env',return_value=DeepSeekClient('test')):
            rt=build_runtime(pack,Path(self.tmp.name))
            rt.workflow=self.w;rt.group_id=self.g.conversation_id
            save_session(rt)
            restored=load_session(rt.root)
        self.assertEqual(restored.workflow.applications[app['application_id']]['publisher_id'],'release')
        self.assertEqual(restored.workflow.application_tasks[self.task]['application_id'],app['application_id'])
        self.assertIn('register_application',{s.name for s in restored.workflow.local.list_tools()})

    def test_formal_workflow_can_publish_without_breaking_c_journal(self):
        from contracts import CallTool,Delegate,RespondToDelegation
        def decide(ctx):
            if ctx.active_subtask.status=='proposed':return RespondToDelegation(ctx.active_subtask.subtask_id,'accept')
            if ctx.agent_id=='lead':
                if not ctx.tool_records:return CallTool('register_application',{'name':'Booking','publisher_id':'release'})
                if not any(s.parent_subtask_id==ctx.active_subtask.subtask_id for s in ctx.subtasks):return Delegate('release','publish')
                return Finish('completed','http://127.0.0.1:1234/')
            app=next(iter(self.w.applications.values()))
            if not ctx.tool_records:return CallTool('start_app',{'app_id':app['runtime_app_id'],'script':'app.py'})
            return Finish('completed','running')
        self.w.agents.decide=decide
        for _ in range(8):
            update=self.w.run_until_blocked(self.task,'user')
            if update.status=='completed':break
        self.assertEqual(update.status,'completed',self.w.get_run(self.task))
        self.assertIsNone(self.w.get_run(self.task).error)


if __name__=='__main__':unittest.main()
