"""Per-application identity and deployment policy; C still owns isolated data."""
from dataclasses import asdict
import json
from uuid import uuid4

from contracts import ToolResult, ToolSpec


def catalog(workflow, group_id):
    return [dict(value, application_id=key) for key, value in workflow.applications.items()
            if value['group_id'] == group_id]


def bind(workflow, task_id, selection=None):
    run = workflow.runs[task_id]
    selection = validate_selection(workflow, run.group_id, selection)
    selection = selection or {}
    mode = selection.get('mode', 'new' if not catalog(workflow, run.group_id) else 'none')
    app_id = selection.get('application_id')
    if mode == 'update':
        app = workflow.applications.get(app_id)
        if not app or app['group_id'] != run.group_id:
            raise ValueError('要修改的应用不属于当前会话，请重新明确应用名称。')
        if app['publisher_id'] not in workflow._agent_ids(run.group_id):
            raise ValueError('原发布者已不在当前团队，请先明确发布职责交接，不能自动换一个数据空间。')
    workflow.application_tasks[task_id] = dict(mode=mode, application_id=app_id if mode=='update' else None)


def validate_selection(workflow, group_id, selection=None):
    selection=selection or {}
    mode=selection.get('mode', 'new' if not catalog(workflow,group_id) else 'none')
    if mode not in {'new','update','none','adopt'}:
        raise ValueError('请明确是新建应用，还是修改已有应用，并说明应用名称。')
    if mode=='update':
        app=workflow.applications.get(selection.get('application_id'))
        if not app or app['group_id']!=group_id:
            raise ValueError('目标应用不存在或不属于当前会话，请重新明确名称。')
        if app['publisher_id'] not in workflow._agent_ids(group_id):
            raise ValueError('原发布者已离开团队，请先明确职责交接。')
    return dict(mode=mode,application_id=selection.get('application_id') if mode=='update' else None)


class ApplicationTools:
    """Wrap LocalTools without changing its Protocol or crossing agent filesystems."""
    def __init__(self, workflow, delegate):
        self.workflow = workflow
        self.delegate = delegate.delegate if isinstance(delegate, ApplicationTools) else delegate

    def __getattr__(self, name):
        return getattr(self.delegate, name)

    def list_tools(self):
        from evaluation.browser_checks import cases_schema
        specs = list(self.delegate.list_tools())
        if not any(s.name == 'start_app' for s in specs):
            return tuple(specs)
        specs.append(ToolSpec('list_applications', '列出当前会话正式应用、发布者、固定运行编号，以及未登记旧实例。正式地址只从登记应用交付。',
                              {'type':'object','properties':{},'required':[],'additionalProperties':False}, False))
        specs.append(ToolSpec('register_application', '仅协调者：新应用指定唯一publisher_id并生成固定编号；续作不得重新登记。接管已有实例须existing_app_id及用户批准，不迁移或复制业务数据。',
            {'type':'object','properties':{'name':{'type':'string'},'publisher_id':{'type':'string'},'existing_app_id':{'type':'string'}},
             'required':['name','publisher_id'],'additionalProperties':False},False))
        specs.append(ToolSpec('test_browser', '仅用于确需浏览器验证的网页/HTML任务，不用于普通文档。检查自己的应用：cases优先直接传数组，兼容旧JSON字符串；最多8条用例、合计35个动作，每条必须含assert_text或assert_count页面断言。每条从应用首页开始，步骤内部连续；后端业务数据保留，页面临时变量不保留。name、steps必填，criterion_ids为可选字符串数组。fill/select/assert_text的value为字符串，assert_count的value为0至1000整数；click只需selector；reload刷新当前页。assert_response需要path、method、整数status(200至499)，查询参数按实际完整填写；预期4xx仍须同时断言页面提示，5xx不作为通过。正式实例仅允许cases=[]观察页面，任何非空用例均禁止；交互/断言使用purpose=test独立实例。空数组只提供控件，不证明业务验收通过。示例cases=[{"name":"检查标题","steps":[{"action":"assert_count","selector":"h1","value":1}]}]。',
            {'type':'object','properties':{'app_id':{'type':'string'},'cases':cases_schema()},'required':['app_id','cases'],'additionalProperties':False},False))
        return tuple(specs)

    def _browser(self, request, run):
        from dataclasses import asdict, replace
        from local_tools.local_service import _json, _result
        from evaluation.browser_checks import browser_check, normalize_cases
        cases=normalize_cases(request.arguments['cases'])
        formal=next((a for a in self.workflow.applications.values() if a['publisher_id']==request.agent_id and a['runtime_app_id']==request.arguments['app_id']),None)
        if formal and formal['group_id']!=run.group_id:raise PermissionError('该正式应用不属于当前会话。')
        if formal and cases:raise PermissionError('正式实例仅允许cases=[]观察页面；任何非空用例(包括只读断言)都须在purpose=test独立实例执行，不能操作正式业务数据。不要重试正式实例的非空用例。')
        encoded=_json(asdict(request))
        with self.delegate._storage.transaction() as db:
            old=db.execute('SELECT request_json,result_json FROM operations WHERE task_id=? AND action_id=?',(request.task_id,request.action_id)).fetchone()
            if old:
                if old[0]!=encoded:raise PermissionError('操作编号不能更改参数。')
                return _result(old[1]) if old[1] else ToolResult(request.task_id,request.action_id,'unknown',{},error='浏览器操作结果未确认，不自动重做。')
        query=replace(request,action_id=request.action_id+'-status',tool_name='app_status',arguments={'app_id':request.arguments['app_id']})
        status=self.delegate.execute(query)
        if status.status!='succeeded' or not status.data.get('url'):raise ValueError('自己的测试应用未就绪。请先用purpose=test启动，或核查状态。')
        with self.delegate._storage.transaction() as db:db.execute('INSERT INTO operations VALUES (?,?,?,NULL)',(request.task_id,request.action_id,encoded))
        report=browser_check(url=status.data['url'],cases=cases)
        # Observation alone supplies selectors, never a functional test pass.
        data={'browser':report,**{k:status.data[k] for k in ('code_version','source_manifest') if k in status.data}}
        if report['status']!='passed':
            data['error_kind']='browser_check_failed' if report['status']=='failed' else 'browser_unavailable'
            data['retry_hint']='先查看browser.failure和cases中的具体失败步骤、当前页面与控件；区分测试写法和应用错误后再修正，不盲目重做。'
        result=ToolResult(request.task_id,request.action_id,'succeeded' if report['status']=='passed' else 'failed' if report['status']=='failed' else 'unknown',
                          data,error=None if report['status']=='passed' else report.get('reason','实际页面检查未通过。'))
        with self.delegate._storage.transaction() as db:db.execute('UPDATE operations SET result_json=? WHERE task_id=? AND action_id=?',(_json(asdict(result)),request.task_id,request.action_id))
        return result

    def execute(self, request):
        wf = self.workflow
        run = wf.runs.get(request.task_id)
        if request.tool_name not in {'register_application','list_applications','start_app','stop_app','app_status','export_app_data','test_browser'}:
            return self.delegate.execute(request)
        try:
            if run is None or request.agent_id not in wf._agent_ids(run.group_id):
                raise PermissionError('应用操作不属于当前会话。')
            step = run.steps.get(request.subtask_id)
            if not step or step.assignee_id != request.agent_id:
                raise PermissionError('应用操作的执行者与任务步骤不匹配。')
            if request.tool_name == 'test_browser':
                return self._browser(request, run)
            if request.tool_name == 'list_applications':
                with self.delegate._storage.transaction() as db:
                    rows = db.execute('SELECT agent_id,app_id FROM applications').fetchall()
                known = {(a['publisher_id'],a['runtime_app_id']) for a in catalog(wf,run.group_id)}
                legacy = [dict(publisher_id=r[0],runtime_app_id=r[1]) for r in rows
                          if r[0] in wf._agent_ids(run.group_id) and (r[0],r[1]) not in known]
                return ToolResult(request.task_id,request.action_id,'succeeded',{'applications':catalog(wf,run.group_id),'other_instances':legacy})
            binding = wf.application_tasks.get(request.task_id, {})
            # A real clarification answer can resolve an application target; model
            # messages and guesses cannot authorize this change.
            if binding.get('mode') in {'none','clarify'}:
                answers='\n'.join(reply.text or '' for question,reply in run.replies
                                  if reply.sender_id==run.user_id and reply.kind=='answer')
                matches=[a for a in catalog(wf,run.group_id) if a['name'] in answers or a['application_id'] in answers]
                if len(matches)==1:
                    binding={'mode':'update','application_id':matches[0]['application_id']}
                    wf.application_tasks[request.task_id]=binding
            if request.tool_name == 'register_application':
                return self._register(request, run, binding)
            app_id = request.arguments['app_id']
            app = next((a for a in wf.applications.values() if a['publisher_id']==request.agent_id and a['runtime_app_id']==app_id),None)
            if app and app['group_id'] != run.group_id:
                raise PermissionError('该正式应用不属于当前会话。')
            if request.tool_name in {'start_app','stop_app'}:
                if app:
                    if binding.get('application_id') != app['application_id']:
                        raise PermissionError('本次任务没有绑定该正式应用，不能启动或停止它。')
                    if request.arguments.get('purpose') == 'test':
                        raise PermissionError('测试不能使用正式应用编号；请用独立编号和purpose=test。')
                elif request.tool_name == 'start_app' and request.arguments.get('purpose') != 'test':
                    raise PermissionError('未登记的实例只能显式purpose=test启动。正式应用请由协调者register_application后交给指定发布者，续作使用原编号。')
            result = self.delegate.execute(request)
            if app and result.status == 'succeeded':
                app['url'] = result.data.get('url')
                app['state'] = result.data.get('state', app.get('state'))
                if request.tool_name == 'start_app':
                    app['source_task_id'] = request.task_id
                    # The C startup journal is unchanged; browser evidence has its
                    # own trusted record and never rewrites the saved ToolResult.
                    from local_tools.app_runner import DockerAppRunner
                    if type(self.delegate._apps.runner) is DockerAppRunner:
                        from evaluation.browser_checks import browser_check
                        from dataclasses import replace
                        from datetime import datetime, timezone
                        report=browser_check(url=result.data['url'])
                        app['web_check']={key:report[key] for key in ('status','reason','page_errors','loading_placeholders') if key in report}
                        app['web_check']['syntax_failed']=sum(not entry['passed'] for entry in report.get('syntax',[]))
                        check=replace(request, action_id=request.action_id+'-web', tool_name='web_readiness', arguments={'app_id':app_id})
                        now= datetime.now(timezone.utc)
                        checked=ToolResult(request.task_id,check.action_id,'succeeded' if report['status'] in {'passed','not_applicable'} else 'failed' if report['status']=='failed' else 'unknown',{'browser':report,**{k:result.data[k] for k in ('code_version','source_manifest') if k in result.data}})
                        wf._record(run,check,checked,now)
            return result
        except (PermissionError, ValueError, KeyError) as error:
            data={}
            if request.tool_name=='test_browser':
                data={'error_kind':'permission_denied' if isinstance(error,PermissionError) else 'invalid_arguments',
                      'retry_hint':'遵守实例和会话权限，不重复尝试被禁止的操作。' if isinstance(error,PermissionError) else '按错误指出的字段和位置修正；优先直接传cases数组，不擅自修复或转换参数。'}
            return ToolResult(request.task_id,request.action_id,'denied',data,error=str(error))

    def _register(self, request, run, binding):
        wf=self.workflow
        if request.agent_id != run.steps[run.root_id].assignee_id:
            raise PermissionError('只有本任务协调者可以登记应用和指定发布者。')
        # Recover exact repeated action after checkpoint interruption, without a second identity.
        old=next((a for a in wf.applications.values() if a.get('registration_action')==request.action_id),None)
        if old:
            if old['registration_arguments'] != request.arguments:
                raise PermissionError('登记请求编号不能改写参数。')
            return ToolResult(request.task_id,request.action_id,'succeeded',dict(old))
        if binding.get('mode')=='none' and not binding.get('application_id') and not request.arguments.get('existing_app_id'):
            approved=any(q.kind=='approval' and q.action_id==request.action_id and r.kind=='approve'
                         and r.sender_id==run.user_id and r.conversation_id==q.conversation_id for q,r in run.replies)
            # An empty group plus its first explicit coordinator registration is
            # enough to correct intake's 'none'. Never adopt an old data volume.
            first=not catalog(wf,run.group_id)
            if first and not approved:
                tests={(r.request.agent_id,r.request.arguments.get('app_id')) for r in run.operations
                       if r.request.tool_name=='start_app' and r.request.arguments.get('purpose')=='test' and r.result.status=='succeeded'}
                members=wf._agent_ids(run.group_id)
                with self.delegate._storage.transaction() as db:
                    old_rows=db.execute('SELECT agent_id,app_id,source_task_id FROM applications').fetchall()
                first=not any(row[0] in members and not (row[2]==request.task_id and (row[0],row[1]) in tests) for row in old_rows)
            if approved or first:binding=dict(mode='new',application_id=None)
        if binding.get('mode') not in {'new','adopt'} or binding.get('application_id'):
            raise PermissionError('续作或未明确新建的任务不能重复登记；先明确目标应用。')
        publisher=request.arguments['publisher_id']
        if publisher not in wf._agent_ids(run.group_id):
            raise PermissionError('发布者必须是当前团队成员。')
        name=request.arguments['name'].strip()
        if not name or len(name)>120:
            raise ValueError('应用名称须为1至120个字符。')
        if any(a['name'].casefold()==name.casefold() for a in catalog(wf,run.group_id)):
            raise PermissionError('已有同名正式应用，请绑定原应用进行升级。')
        existing=request.arguments.get('existing_app_id')
        if existing:
            # The actual authenticated HumanReply is required, not a model flag.
            if not any(q.action_id==request.action_id and r.kind=='approve' for q,r in run.replies):
                raise PermissionError('接管旧实例需要用户批准。')
            with self.delegate._storage.transaction() as db:
                row=db.execute('SELECT 1 FROM applications WHERE agent_id=? AND app_id=?',(publisher,existing)).fetchone()
            if row is None:raise ValueError('指定发布者没有这个旧实例。')
            if any(a['publisher_id']==publisher and a['runtime_app_id']==existing for a in wf.applications.values()):
                raise PermissionError('该实例已经登记，不能重复接管。')
        app_id=uuid4().hex
        app=dict(application_id=app_id, name=name, group_id=run.group_id,publisher_id=publisher,
                 runtime_app_id=existing or 'app-'+app_id, source_task_id=None,url=None,state='registered',
                 registration_action=request.action_id,registration_arguments=dict(request.arguments))
        wf.applications[app_id]=app
        wf.application_tasks[request.task_id]={'mode':'update','application_id':app_id}
        return ToolResult(request.task_id,request.action_id,'succeeded',dict(app))


def context_text(workflow, run):
    apps=catalog(workflow,run.group_id)
    binding=workflow.application_tasks.get(next((key for key,value in workflow.runs.items() if value is run),''),{})
    return '应用登记与本任务目标（后端约束）：'+json.dumps({'binding':binding,'applications':apps,'acceptance':[dict(criterion_id=str(i),description=c.get('description','')) for i,c in enumerate(workflow.acceptance.get(next((k for k,v in workflow.runs.items() if v is run),''),()))]},ensure_ascii=False)


def delivery_error(workflow, run, summary):
    binding=workflow.application_tasks.get(next((key for key,value in workflow.runs.items() if value is run),''),{})
    app=workflow.applications.get(binding.get('application_id'))
    starts=[r for r in run.operations if r.request.tool_name=='start_app' and r.result.status=='succeeded']
    if not app:
        return '只启动了独立测试实例，不能作为正式应用交付；请先由协调者明确正式应用和发布者。' if starts and binding.get('mode') in {'new','update','adopt'} else None
    if app.get('state')!='running' or app.get('source_task_id')!=run.steps[run.root_id].task_id:
        return '正式应用尚未由指定发布者完成本次启动或升级，不能宣称已交付。'
    if app.get('web_check',{}).get('status') in {'failed','unverified'}:
        return '实际网页检查未通过或未完成，不能宣称网页可用；请修复页面、在测试实例验证后再启动正式版本。可如实交付partial。'
    from evaluation.evidence import browser_evidence
    _,_,_,cases,_=browser_evidence(run)
    interaction=any(c.get('status')=='passed' and c.get('assertions',0)>0 for _,c in cases)
    claims=('前端可用性已被证明','浏览器验证通过','浏览器测试通过','页面测试通过','全部验收通过','browser tests passed','fully tested')
    if not interaction and any(word in summary.lower() for word in claims):
        return '没有实际浏览器交互断言支持该验收结论；请执行真实测试，或明确写为尚未验证。'
    import re
    urls=re.findall(r'http://127[.]0[.]0[.]1:\d+',summary)
    official=(app.get('url') or '').rstrip('/')
    known={r.result.data.get('url','').rstrip('/') for task in workflow.runs.values() if task.group_id==run.group_id
           for r in task.operations if r.request.tool_name in {'start_app','app_status'} and r.result.status=='succeeded'}
    if any(url != official and url in known for url in urls):
        return '总结引用了其他本机实例地址；正式交付只能引用本任务登记应用的实际地址。'
    return None
