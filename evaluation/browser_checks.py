"""Trusted browser harness: fixed local targets, bounded cases, no model JavaScript."""
import json
import os
from pathlib import Path
import sys
from local_tools._process import communicate_bounded

MAX_CASES = 8
MAX_STEPS = 35


def cases_schema():
    """Shared tool description; the backend remains the authoritative validator."""
    return {'type':['array','string'], 'maxItems':MAX_CASES,
        'description':'优先直接传数组；兼容旧JSON数组字符串。最多8条用例、合计35个动作。每条从首页开始，内部步骤连续；不清空后端数据。',
        'items':{'type':'object','required':['name','steps'],'properties':{
            'name':{'type':'string'},'criterion_ids':{'type':'array','items':{'type':'string'}},
            'steps':{'type':'array','items':{'type':'object','required':['action'],'properties':{
                'action':{'type':'string','enum':['fill','select','click','reload','assert_text','assert_count','assert_response']},
                'selector':{'type':'string','maxLength':500},
                'value':{'type':['string','integer'],'description':'fill/select/assert_text用字符串(最多2000字符)；assert_count用0至1000的整数，不能加引号。'},
                'path':{'type':'string','maxLength':500,'description':'assert_response使用本应用绝对路径；如有查询参数，须完整填写。'},
                'method':{'type':'string','enum':['GET','POST','PUT','PATCH','DELETE','HEAD','OPTIONS']},
                'status':{'type':'integer','minimum':200,'maximum':499}}}}}}}


def normalize_cases(cases):
    """Accept native arrays and old JSON strings; never repair or coerce invalid input."""
    if isinstance(cases,str):
        try:cases=json.loads(cases)
        except json.JSONDecodeError as error:
            raise ValueError(f'cases的JSON字符串无效：第{error.lineno}行第{error.colno}列；请优先直接传数组，不猜测修复。') from error
    validate_cases(cases)
    return list(cases)


def browser_check(*,url=None,html=None,cases=()):
    cases=normalize_cases(cases)
    candidates=[os.environ.get('NLP_BROWSER_EXECUTABLE',''),
                r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
                r'C:\Program Files\Google\Chrome\Application\chrome.exe']
    executable=next((p for p in candidates if p and Path(p).is_file()),None)
    payload={'url':url,'html':html,'cases':cases,'executable':executable}
    try:
        code,out,err,timed_out,overflow=communicate_bounded([sys.executable,'-B',str(Path(__file__).with_name('browser_worker.py'))],
            json.dumps(payload,ensure_ascii=True).encode(),40,256*1024)
        if timed_out or overflow or code:return {'status':'unverified','reason':'浏览器检查未完成或超时；不能认定通过。'}
        return json.loads(out)
    except (OSError,ValueError) as error:return {'status':'unverified','reason':str(error)[:1000]}


def validate_cases(cases):
    if not isinstance(cases,list) and not isinstance(cases,tuple):raise ValueError('cases必须为数组。')
    if len(cases)>MAX_CASES:raise ValueError('cases一次最多8条浏览器用例，请分批提交。')
    count=0
    for case_index,case in enumerate(cases,1):
        location=f'cases第{case_index}条用例'
        if not isinstance(case,dict) or not isinstance(case.get('name'),str) or not isinstance(case.get('steps'),list):raise ValueError(location+'需要字符串name和数组steps。')
        ids=case.get('criterion_ids',[])
        if not isinstance(ids,list) or any(not isinstance(i,str) for i in ids):raise ValueError(location+'的criterion_ids必须为验收项编号字符串数组。')
        assertion=False
        for step_index,step in enumerate(case['steps'],1):
            count+=1
            try:
                if not isinstance(step,dict) or not isinstance(step.get('action'),str) or step['action'] not in {'fill','select','click','reload','assert_text','assert_count','assert_response'}:raise ValueError('action不受支持；不接受JavaScript或其他脚本执行。')
                if step['action']=='assert_response':
                    path=step.get('path');method=step.get('method');status=step.get('status')
                    from urllib.parse import urlsplit
                    if not isinstance(path,str) or not path.startswith('/') or path.startswith('//') or len(path)>500 or urlsplit(path).fragment:raise ValueError('assert_response.path必须为本机应用绝对路径，最多500字符，不含片段标识。')
                    if not isinstance(method,str) or method not in {'GET','POST','PUT','PATCH','DELETE','HEAD','OPTIONS'}:raise ValueError('assert_response.method必须为GET/POST/PUT/PATCH/DELETE/HEAD/OPTIONS。')
                    if type(status) is not int or not 200<=status<500:raise ValueError('assert_response.status必须为200至499的整数；服务端5xx不能作为通过依据。')
                if step['action'] not in {'reload','assert_response'} and (not isinstance(step.get('selector'),str) or len(step['selector'])>500):raise ValueError('selector必须为不超过500字符的字符串。')
                if step['action'] in {'fill','select','assert_text'} and (not isinstance(step.get('value'),str) or len(step['value'])>2000):raise ValueError('value必须为不超过2000字符的字符串。')
                if step['action']=='assert_count' and (type(step.get('value')) is not int or not 0<=step['value']<=1000):raise ValueError('assert_count需要整数value(0至1000)，不能传字符串。')
                assertion |= step['action'] in {'assert_text','assert_count'}
            except (ValueError,TypeError) as error:
                raise ValueError(f'{location}第{step_index}步：{error}') from error
        if not assertion:raise ValueError(location+'必须包含实际页面断言assert_text或assert_count；响应状态不能单独代替页面结果。')
    if count>MAX_STEPS:raise ValueError(f'cases合计{count}个动作，一次最多35个动作，请分批提交。')
