"""Read existing task evidence only. No model, browser launch, tool execution or human verdict."""
import json


def _cases_key(value):
    # Native arrays and legacy JSON strings identify the same test plan.
    if isinstance(value,str):
        try:value=json.loads(value)
        except ValueError:return value
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))


def evidence(run, *, per_step=False):
    latest={}
    records=getattr(run,'tool_records',getattr(run,'operations',()))
    delivered={a.artifact_id for a in getattr(run,'artifacts',())}
    from evaluation.retest import current_records
    for record in current_records(records):
        if record.request.tool_name=='html_readiness' and getattr(run,'status',None)=='completed' and record.request.arguments.get('artifact_id') not in delivered:continue
        if record.request.tool_name not in {'test_browser','web_readiness','html_readiness','test_script','run_script'}:continue
        args=record.request.arguments
        key=(record.request.subtask_id if per_step else None,record.request.agent_id,record.request.tool_name,args.get('app_id'),args.get('artifact_id'),args.get('script'),args.get('test_file'),_cases_key(args.get('cases')))
        latest[key]=record
    return list(latest.values())


def browser_evidence(run):
    records=evidence(run)
    web=[r for r in records if r.request.tool_name in {'test_browser','web_readiness','html_readiness'}]
    failed=[r for r in web if r.result.data.get('browser',{}).get('status')=='failed']
    cases=[(r,c) for r in web if r.result.status=='succeeded' and r.result.data.get('browser',{}).get('status')=='passed' for c in r.result.data.get('browser',{}).get('cases',[])]
    mapped={key for _,case in cases if case.get('status')=='passed' and case.get('assertions',0)>0 for key in case.get('criterion_ids',[])}
    return records,web,failed,cases,mapped


def _file_checks(step,criteria,read_artifact):
    """Apply only explicit filename/content rules to this step's declared artifacts."""
    checks=[]
    if read_artifact is None:return checks
    for item in criteria:
        rule=item.get('rule');expected=item.get('expected')
        if rule not in {'artifact_exists','artifact_contains','artifact_equals'}:continue
        name=expected if isinstance(expected,str) else expected.get('name') if isinstance(expected,dict) else None
        matching=[ref for ref in step.artifacts if ref.name==name]
        if not matching:continue  # Do not attribute another step's file condition to this one.
        check={'kind':rule,'status':'unverified','evidence':'对应文件尚无法核验。'}
        try:
            content=read_artifact(matching[0])
            if rule=='artifact_exists':passed=True;reason='指定交付文件真实存在且可读。'
            else:
                text=expected.get('text') if isinstance(expected,dict) else None
                if not isinstance(text,str):raise ValueError('未提供明确预期文本，不能推断通过。')
                actual=content.decode('utf8')
                passed=(actual==text) if rule=='artifact_equals' else text in actual
                reason='指定文件内容满足明确文本规则。' if passed else '指定文件内容不满足明确文本规则。'
            check.update(status='passed' if passed else 'failed',evidence=reason+'不扩展为内容质量认证。')
        except (OSError,ValueError,KeyError,UnicodeError) as error:check['evidence']='指定文件核验未完成：'+str(error)[:250]
        checks.append(check)
    return checks


def subtasks(run, overrides=None, application_bound=False, *, criteria=(), read_artifact=None, formal_application=None):
    """Return local-rule verdicts; old overrides are accepted for compatibility but ignored.

    Each step uses its own tests/files/deployment evidence. A browser failure in
    another step affects goal acceptance, not unrelated backend test results.
    """
    records=evidence(run,per_step=True)
    rows=[]
    for step in run.subtasks:
        if step.parent_subtask_id is None:continue
        own=[r for r in records if r.request.subtask_id==step.subtask_id and r.request.agent_id==step.assignee_id]
        checks=[]
        for record in own:
            result=record.result
            if record.request.tool_name=='test_script':
                valid=(result.status=='succeeded' and type(result.data.get('tests_passed')) is int and result.data['tests_passed']>0
                       and type(result.data.get('tests_run')) is int and result.data['tests_run']>=result.data['tests_passed']
                       and all(result.data.get(k)==0 for k in ('tests_failed','tests_errors')))
                checks.append(dict(kind='script_test',status='passed' if valid else 'failed' if result.status in {'failed','denied'} else 'unverified',
                    evidence='真实脚本测试通过；仅覆盖该测试，不代表网页交互通过。' if valid else '代码已变化，需要使用test_script复测当前版本。' if result.data.get('stale_evidence') else '脚本测试未通过或缺少完整实际测试计数。'))
            elif record.request.tool_name in {'test_browser','html_readiness','web_readiness'}:
                report=result.data.get('browser',{})
                if report.get('status')=='failed':
                    checks.append(dict(kind='browser',status='failed',evidence='该子任务实际页面或浏览器检查失败。'))
                elif report.get('status')=='unverified':
                    checks.append(dict(kind='browser',status='unverified',evidence=report.get('reason') or '该子任务浏览器检查未完成。'))
                elif record.request.tool_name=='test_browser' and report.get('cases'):
                    passed=(result.status=='succeeded' and report.get('status')=='passed'
                            and all(c.get('status')=='passed' and c.get('assertions',0)>0 for c in report['cases']))
                    checks.append(dict(kind='browser',status='passed' if passed else 'unverified',evidence='实际浏览器操作及断言通过；仅覆盖已执行用例。' if passed else '浏览器交互检查未完成。'))
        # A publisher need not repeat the developer's business tests. Its own
        # deployment check requires the registered identity and recorded readiness.
        if formal_application and formal_application.get('publisher_id')==step.assignee_id:
            app_id=formal_application['runtime_app_id']
            starts=[r for r in run.tool_records if r.request.subtask_id==step.subtask_id and r.request.agent_id==step.assignee_id
                    and r.request.tool_name=='start_app' and r.request.arguments.get('app_id')==app_id]
            if starts:
                start=starts[-1];ready=[r for r in own if r.request.tool_name=='web_readiness' and r.request.arguments.get('app_id')==app_id]
                outcome=ready[-1].result.data.get('browser',{}).get('status') if ready else None
                passed=(start.result.status=='succeeded' and start.result.data.get('state')=='running' and outcome in {'passed','not_applicable'})
                status='passed' if passed else 'failed' if start.result.status in {'failed','denied'} or outcome=='failed' else 'unverified'
                checks.append(dict(kind='deployment',status=status,evidence='登记的正式实例启动及页面就绪检查通过；不代替业务验收。' if passed else '正式启动或页面就绪检查未通过/未完成。'))
        checks.extend(_file_checks(step,criteria,read_artifact))
        status='unverified';reason='未取得可适用的本地检查证据；自动记为未验证，不需要人工确认。'
        if step.status in {'failed','partial','declined','cancelled'}:status='failed';reason='子任务未完整完成：'+step.status
        elif step.status!='completed':reason='子任务尚未结束。'
        elif any(c['status']=='failed' for c in checks):status='failed';reason='至少一项适用的程序检查未通过。'
        elif checks and all(c['status']=='passed' for c in checks):status='passed';reason='适用的本地程序检查全部通过；覆盖范围见checks。'
        elif checks:reason='适用检查尚未取得完整结果，自动保留为未验证。'
        rows.append(dict(subtask_id=step.subtask_id,goal=step.goal,agent_id=step.assignee_id,execution_status=step.status,
                         status=status,evidence=reason,method='local_rules',checks=checks))
    return rows
