"""Isolated browser-check process. Input is a trusted local target, never Python/JS commands."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from html.parser import HTMLParser
from urllib.parse import urlsplit


class Scripts(HTMLParser):
    def __init__(self):super().__init__();self.items=[];self.current=None
    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        if tag=='script' and not attrs.get('src') and attrs.get('type','') in ('','text/javascript','application/javascript','module'):
            self.current=[attrs.get('type',''),'']
    def handle_data(self,data):
        if self.current is not None:self.current[1]+=data
    def handle_endtag(self,tag):
        if tag=='script' and self.current is not None:self.items.append(self.current);self.current=None


def main(payload):
    import playwright
    from playwright.sync_api import sync_playwright
    # Browser/driver receive no model API keys, Git credentials or user profile.
    safe={k:v for k,v in os.environ.items() if k.upper() in {'PATH','SYSTEMROOT','WINDIR','TEMP','TMP','COMSPEC','PATHEXT'}}
    os.environ.clear();os.environ.update(safe)
    url=payload.get('url')
    if url and (urlsplit(url).scheme!='http' or urlsplit(url).hostname!='127.0.0.1' or not urlsplit(url).port):
        raise ValueError('Browser target must be the registered local application URL.')
    origin=f'http://127.0.0.1:{urlsplit(url).port}' if url else None
    report={'status':'passed','syntax':[],'page_errors':[],'request_errors':[],'cases':[]}
    with sync_playwright() as engine:
        executable=payload.get('executable')
        options={'headless':True,'env':safe}
        if executable:options['executable_path']=executable
        browser=engine.chromium.launch(**options)
        try:
            context=browser.new_context(accept_downloads=False,service_workers='block')
            def route(r):
                p=urlsplit(r.request.url)
                if origin and f'{p.scheme}://{p.hostname}:{p.port}'==origin:r.continue_()
                else:r.abort()
            context.route('**/*',route)
            context.route_web_socket('**/*',lambda ws:ws.close())
            page=context.new_page();page.set_default_timeout(3500)
            page.on('pageerror',lambda e:report['page_errors'].append(str(e)[:1000]))
            responses={}
            observed=[]
            pending=set()
            page.on('request',lambda r:pending.add(r) if r.resource_type in {'fetch','xhr'} else None)
            page.on('requestfinished',lambda r:pending.discard(r))
            def failed_request(request):
                pending.discard(request)
                # Navigation may discard an already successful fetch response body.
                # Actual connection failures and HTTP failures remain failures.
                if request.failure=='net::ERR_ABORTED' and 200<=responses.get(request,0)<300:return
                report['request_errors'].append({'url':request.url[:300],'error':request.failure})
            def response_received(response):
                responses[response.request]=response.status
                entry={'url':response.url,'method':response.request.method,'status':response.status}
                observed.append(entry)
                if response.status>=400:report['request_errors'].append(entry)
            page.on('requestfailed',failed_request)
            page.on('response',response_received)
            page.on('dialog',lambda d:d.accept('browser-test') if payload.get('cases') else d.dismiss())
            def settle_requests():
                # A repeated assertion may already match the old page text.
                # Drain actual click-triggered fetches before checking that text.
                page.wait_for_timeout(50)
                for _ in range(70):
                    if not pending:return
                    page.wait_for_timeout(50)
                raise ValueError('页面请求未在检查时限内完成。')

            def snapshot():
                # Capture the failure page, not the old initial DOM. Bounded and best effort.
                details={'url':page.url}
                try:details['body']=page.locator('body').inner_text(timeout=1200)[:4000]
                except Exception:details['body']='页面正文暂时无法读取。'
                try:
                    details['controls']=page.locator('input,select,button,textarea').evaluate_all("els=>els.slice(0,60).map(e=>({tag:e.tagName,id:e.id,name:e.name,type:e.type,text:e.innerText.slice(0,300),value:(e.value||'').slice(0,200)}))")
                except Exception:details['controls']=[]
                return details

            if url:
                response=page.goto(url,wait_until='domcontentloaded',timeout=8000)
                html=response.text() if response else ''
                report['http_status']=response.status if response else None
                if response and response.status>=400:
                    return {**report,'status':'failed','reason':'应用首页返回HTTP错误，不能认定页面就绪。',
                            'failure':dict(phase='initial_load',case_index=0,step_index=0,**snapshot())}
                if 'html' not in (response.headers.get('content-type','') if response else ''):
                    return {**report,'status':'not_applicable','reason':'首页不是HTML；浏览器交互不适用，仍需API业务测试。'}
            else:
                html=payload['html'];page.set_content(html,wait_until='domcontentloaded',timeout=8000)
            parser=Scripts();parser.feed(html)
            node=Path(playwright.__file__).parent/'driver'/('node.exe' if os.name=='nt' else 'node')
            for index,(kind,code) in enumerate(parser.items[:20]):
                command=[str(node),'--check','--input-type=module' if kind=='module' else '--input-type=commonjs']
                checked=subprocess.run(command,input=code,capture_output=True,text=True,encoding='utf8',timeout=3,
                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                report['syntax'].append({'script':index,'passed':checked.returncode==0,'error':checked.stderr[:1800]})
            page.wait_for_timeout(800)
            # Allow slow initialization a bounded grace period; never hang forever.
            for _ in range(6):
                loading=page.get_by_text(re.compile(r'^(加载中[.。…]*|Loading[.。…]*)$',re.I)).count()
                if not loading or report['page_errors']:break
                page.wait_for_timeout(400)
            report['body']=page.locator('body').inner_text(timeout=2500)[:7000]
            report['controls']=page.locator('input,select,button,textarea').evaluate_all("els=>els.slice(0,60).map(e=>({tag:e.tagName,id:e.id,name:e.name,type:e.type,text:e.innerText,value:e.value}))")
            report['loading_placeholders']=page.locator('body *').evaluate_all("els=>els.filter(e=>e.children.length===0&&e.getClientRects().length&&/^(加载中[.。…]*|Loading[.。…]*)$/i.test(e.textContent.trim())).map(e=>e.textContent.trim()).slice(0,10)")
            if report['page_errors'] or report['request_errors'] or any(not c['passed'] for c in report['syntax']) or report['loading_placeholders']:
                report['status']='failed'
            for case_index,case in enumerate(payload.get('cases',[]),1):
                item={'name':case['name'],'criterion_ids':case.get('criterion_ids',[]),'status':'passed','assertions':0}
                response_start=len(observed);expected_responses=[]
                step_index=0;step=None;phase='case_start'
                try:
                    # The first case is already at the entry page. Subsequent cases
                    # reset navigation only; never clear cookies, storage or app data.
                    if case_index>1:
                        if url:
                            response=page.goto(url,wait_until='domcontentloaded',timeout=8000)
                            if not response or response.status>=400:raise ValueError('用例起点首页未成功加载。')
                        else:
                            # set_content alone retains the JS global realm; a real
                            # navigation is required before reloading standalone HTML.
                            page.goto('about:blank',wait_until='domcontentloaded',timeout=8000)
                            page.set_content(html,wait_until='domcontentloaded',timeout=8000)
                        settle_requests()
                    phase='action'
                    for step_index,step in enumerate(case['steps'],1):
                        action=step['action']
                        if action=='reload':page.reload(wait_until='domcontentloaded',timeout=8000);continue
                        if action=='assert_response':
                            target=origin+step['path'] if origin else None
                            found=[]
                            for _ in range(70):
                                found=[r for r in observed[response_start:] if r['url']==target and r['method']==step['method'] and r['status']==step['status']]
                                if found:break
                                page.wait_for_timeout(50)
                            if not found:raise ValueError('未观察到本用例预期的HTTP响应；请核对实际path(包括查询参数)、method和status。')
                            expected_responses.extend(found);item['assertions']+=1
                            continue
                        locator=page.locator(step['selector'])
                        if action=='fill':locator.fill(step['value'])
                        elif action=='select':locator.select_option(step['value'])
                        elif action=='click':
                            locator.click();settle_requests()
                        elif action=='assert_text':
                            from playwright.sync_api import expect
                            expect(locator).to_contain_text(step['value'],timeout=3500);item['assertions']+=1
                        elif action=='assert_count':
                            from playwright.sync_api import expect
                            expect(locator).to_have_count(step['value'],timeout=3500);item['assertions']+=1
                    phase='verification'
                    settle_requests()
                    if not item['assertions']:raise ValueError('Case has no actual assertion.')
                    if report['page_errors']:raise ValueError('Browser JavaScript error.')
                    # Mark only observed, explicitly asserted responses after all
                    # page assertions in the same case have succeeded.
                    for response in expected_responses:response['expected']=True
                    if expected_responses:item['expected_responses']=[dict(r) for r in expected_responses]
                except Exception as error:
                    failure=dict(case_index=case_index,case_name=case['name'],phase=phase,
                                 step_index=step_index,step=step,error_type=type(error).__name__,**snapshot())
                    item.update(status='failed',error=str(error)[:1400],failure=failure)
                    report['failure']=failure
                report['cases'].append(item)
                if item['status']=='failed':report['status']='failed';break
            report['expected_responses']=[dict(r) for r in observed if r.get('expected')]
            report['request_errors']=[error for error in report['request_errors'] if not error.get('expected',False)]
            if report['page_errors'] or report['request_errors']:
                report['status']='failed'
            if report['status']=='failed' and 'failure' not in report:
                report['failure']=dict(phase='page_check',case_index=len(report['cases']),step_index=0,
                                       error_type='PageCheckError',**snapshot())
            # Closing the browser may cancel unrelated late requests. Freeze the
            # completed-check snapshot before cleanup can mutate event lists.
            return json.loads(json.dumps(report))
        finally:browser.close()


if __name__=='__main__':
    try:
        raw=sys.stdin.buffer.read(1024*1024+1)
        if len(raw)>1024*1024:raise ValueError('Browser payload too large.')
        output=main(json.loads(raw))
    except Exception as error:output={'status':'unverified','reason':str(error)[:1800]}
    print(json.dumps(output,ensure_ascii=True))
