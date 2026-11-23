"""Trusted browser harness: fixed local targets, bounded cases, no model JavaScript."""
import json
import os
from pathlib import Path
import sys
from local_tools._process import communicate_bounded


def browser_check(*,url=None,html=None,cases=()):
    validate_cases(cases)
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
    if len(cases)>8:raise ValueError('一次最多8条浏览器用例。')
    count=0
    for case in cases:
        if not isinstance(case,dict) or not isinstance(case.get('name'),str) or not isinstance(case.get('steps'),list):raise ValueError('每条用例需要name和steps。')
        ids=case.get('criterion_ids',[])
        if not isinstance(ids,list) or any(not isinstance(i,str) for i in ids):raise ValueError('criterion_ids必须为验收项编号字符串数组。')
        assertion=False
        for step in case['steps']:
            count+=1
            if not isinstance(step,dict) or step.get('action') not in {'fill','select','click','reload','assert_text','assert_count','assert_response'}:raise ValueError('不支持该浏览器动作；不接受脚本执行。')
            if step['action']=='assert_response':
                path=step.get('path');method=step.get('method');status=step.get('status')
                from urllib.parse import urlsplit
                if not isinstance(path,str) or not path.startswith('/') or path.startswith('//') or len(path)>500 or urlsplit(path).fragment:raise ValueError('响应断言path必须为本机应用中的绝对路径。')
                if method not in {'GET','POST','PUT','PATCH','DELETE','HEAD','OPTIONS'}:raise ValueError('响应断言需要明确HTTP method。')
                if type(status) is not int or not 200<=status<500:raise ValueError('响应断言status必须为200至499；服务端5xx不能作为通过依据。')
            if step['action'] not in {'reload','assert_response'} and (not isinstance(step.get('selector'),str) or len(step['selector'])>500):raise ValueError('动作需要有限长度的selector。')
            if step['action'] in {'fill','select','assert_text'} and (not isinstance(step.get('value'),str) or len(step['value'])>2000):raise ValueError('动作value必须为字符串。')
            if step['action']=='assert_count' and (type(step.get('value')) is not int or not 0<=step['value']<=1000):raise ValueError('assert_count需要整数value。')
            assertion |= step['action'] in {'assert_text','assert_count'}
        if not assertion:raise ValueError('每条用例必须包含实际页面断言；响应状态不能单独代替页面结果。')
    if count>35:raise ValueError('一次最多35个动作。')
