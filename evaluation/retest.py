"""Derive current-version evidence without deleting or editing historical ToolRecords."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from pathlib import PurePosixPath
import json


def _digest(text):return sha256(text.encode('utf-8')).hexdigest()


def _manifest(value):
    return value if isinstance(value,dict) and all(isinstance(k,str) and isinstance(v,str) for k,v in value.items()) else {}


def _plan(record):
    value=record.request.arguments.get('cases',[])
    if isinstance(value,str):
        try:value=json.loads(value)
        except ValueError:return []
    return value if isinstance(value,list) else []


def _step_covers(old,new):
    old={k:v for k,v in old.items() if k!='selector'}
    new={k:v for k,v in new.items() if k!='selector'}
    if old.get('action')=='assert_text' and new.get('action')=='assert_text':
        return isinstance(old.get('value'),str) and isinstance(new.get('value'),str) and old['value'] in new['value']
    return old==new


def _covers(old_record,new_record):
    """Require successful real assertions and preserved requirements/actions, not just a new success."""
    old_report=old_record.result.data.get('browser',{})
    report=new_record.result.data.get('browser',{})
    if not isinstance(old_report,dict) or not old_report.get('status'):return False
    if new_record.result.status!='succeeded' or report.get('status')!='passed':return False
    if report.get('page_errors') or report.get('request_errors') or any(not s.get('passed') for s in report.get('syntax',[])):return False
    old_cases=old_report.get('cases',[])
    if not old_cases:
        # A later business test also rechecks the page load. An unexecuted
        # interaction plan, however, still requires its actual cases to be covered.
        if not _plan(old_record):return True
        old_cases=[{'name':c.get('name')} for c in _plan(old_record)]
    old_plans=_plan(old_record);new_plans=_plan(new_record)
    passed=report.get('cases',[])
    for index,case in enumerate(old_cases):
        if index>=len(old_plans):return False
        plan=old_plans[index]
        matched=False
        for j,result in enumerate(passed):
            if result.get('status')!='passed' or result.get('assertions',0)<=0 or j>=len(new_plans):continue
            candidate=new_plans[j]
            ids=set(plan.get('criterion_ids',[]))
            if ids:
                if not ids<=set(candidate.get('criterion_ids',[])):continue
            elif plan.get('name')!=candidate.get('name'):continue
            remaining=iter(candidate.get('steps',[]))
            if all(any(_step_covers(step,new) for new in remaining) for step in plan.get('steps',[])):
                matched=True;break
            # Strict locator ambiguity is a test-addressing failure, not a failed
            # business outcome. Require all old actions and observed text/counts.
            if 'strict mode violation' not in case.get('error',''):continue
            remaining=iter(candidate.get('steps',[]))
            actions=[s for s in plan.get('steps',[]) if not s.get('action','').startswith('assert_')]
            if not all(any(_step_covers(s,n) for n in remaining) for s in actions):continue
            assertions=[s for s in plan.get('steps',[]) if s.get('action','').startswith('assert_')]
            if assertions and all(
                (s.get('action')=='assert_text' and isinstance(s.get('value'),str) and s['value'] in report.get('body',''))
                or any(_step_covers(s,n) for n in candidate.get('steps',[])) for s in assertions):
                matched=True;break
        if not matched:return False
    return True


def current_records(records):
    """Receive the complete task chronology; return a conservative, derived effective view."""
    known={};artifacts={};active={};contexts={}
    tracked={'test_script','test_browser','web_readiness','html_readiness','run_script'}
    for index,record in enumerate(records):
        request=record.request;args=request.arguments;data=record.result.data;actor=request.agent_id
        name=request.tool_name;ok=record.result.status=='succeeded'
        manifest=_manifest(data.get('source_manifest'))
        if name in {'test_script','run_script'} and manifest:
            known.update({(actor,p):h for p,h in manifest.items()})
        if ok and name in {'create_file','update_file'} and isinstance(args.get('text'),str):
            known[(actor,args['path'])]=_digest(args['text'])
        if ok and name=='delete_file':known[(actor,args['path'])]=None
        if ok:
            origin=artifacts.get(args.get('artifact_id')) or artifacts.get(data.get('source_artifact_id'))
            for ref in record.result.artifacts:
                digest=known.get((actor,args.get('path'))) if name in {'create_file','update_file'} else origin
                digest=digest or 'artifact:'+ref.artifact_id
                artifacts[ref.artifact_id]=digest
                known[(ref.owner_agent_id,ref.name)]=digest
        if ok and name=='read_file' and isinstance(data.get('text'),str):known[(actor,args['path'])]=_digest(data['text'])
        if name=='start_app' and ok:
            if manifest:
                # Unlike a status query, a successful start packages the current
                # workspace bytes. Resolve copied historical artifacts accurately.
                known.update({(actor,p):h for p,h in manifest.items()})
            if not manifest:
                paths=args.get('files') or [args.get('script')]
                manifest={p:known[(actor,p)] for p in paths if (actor,p) in known}
            active[(actor,args.get('app_id'))]=(data.get('code_version') or (json.dumps(manifest,sort_keys=True) if manifest else None),manifest)
        elif name in {'app_status','test_browser','web_readiness'} and data.get('code_version'):
            # A continuation task may inspect an already-running instance without
            # starting it again. C's latest observation still identifies its code.
            active[(actor,args.get('app_id'))]=(data['code_version'],manifest)
        if name in tracked:
            version=data.get('code_version')
            if name in {'test_browser','web_readiness'}:
                prior=active.get((actor,args.get('app_id')),(None,{}))
                version=version or prior[0];manifest=manifest or prior[1]
            elif name=='test_script' and not manifest and args.get('script'):
                manifest={args['script']:known[(actor,args['script'])]} if (actor,args['script']) in known else {}
            contexts[index]=(version,dict(manifest))
    def stale(index):
        record=records[index];version,manifest=contexts[index];actor=record.request.agent_id
        if any((actor,p) in known and known[(actor,p)]!=h for p,h in manifest.items()):return True
        if record.request.tool_name in {'test_browser','web_readiness'}:
            current=active.get((actor,record.request.arguments.get('app_id')))
            if version and current and current[0] and version!=current[0]:return True
        return False
    result=[]
    for index,record in enumerate(records):
        if index not in contexts:continue
        old=record.request;is_stale=stale(index);superseded=False
        if old.tool_name=='test_browser':
            for later in range(index+1,len(records)):
                new=records[later].request
                if new.tool_name!='test_browser' or (new.agent_id,new.subtask_id,new.arguments.get('app_id'))!=(old.agent_id,old.subtask_id,old.arguments.get('app_id')):continue
                if stale(later):continue
                if _covers(record,records[later]):superseded=True;break
        elif old.tool_name=='test_script':
            for later in range(index+1,len(records)):
                new=records[later].request
                if new.tool_name!='test_script' or (new.agent_id,new.subtask_id,new.arguments.get('script'))!=(old.agent_id,old.subtask_id,old.arguments.get('script')):continue
                old_test=old.arguments.get('test_file');new_test=new.arguments.get('test_file')
                if old_test!=new_test:
                    if not (not record.result.data.get('source_manifest') and old_test and '/' not in old_test and new_test==str(PurePosixPath(old.arguments['script']).parent/old_test)):continue
                if not stale(later):superseded=True;break
        if superseded:continue
        if is_stale:
            data=deepcopy(record.result.data);data['stale_evidence']=True
            if old.tool_name in {'test_browser','web_readiness','html_readiness'}:
                data['browser']={'status':'unverified','reason':'代码已变化，旧测试不能证明当前版本；需复测相应功能。','cases':[]}
            record=replace(record,result=replace(record.result,status='unknown',data=data,error='代码版本已变化，等待当前版本复测。'))
        result.append(record)
    return result
