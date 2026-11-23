"""Use the default provider assembly to check ordering and short circuiting."""
import json
import os
import unittest
from unittest.mock import patch,MagicMock

from contracts import ToolRequest
from external_tools import service


class SearchPriorityTests(unittest.TestCase):
    def test_default_deepseek_success_does_not_call_other_providers(self):
        first=MagicMock(return_value=[{'title':'result','url':'https://example.com/','snippet':'evidence'}])
        later=MagicMock(side_effect=AssertionError('No duplicate searches'))
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'fake','SERPAPI_API_KEY':'fake'},clear=True),patch.object(service,'SEARCH_PROVIDERS',(('deepseek',first),('serpapi',later),('ddgs',later),('wikipedia',later))):
            result=service.RealExternalTools().execute(ToolRequest('t','s','a','agent','search',{'query':'HKUST'}),None)
        self.assertEqual(result.data['provider'],'deepseek');first.assert_called_once();later.assert_not_called()

    def test_default_chain_falls_back_in_order_and_records_failures(self):
        calls=[]
        def provider(name):
            def run(query,count):
                calls.append(name)
                if name=='deepseek':raise TimeoutError('test timeout')
                if name=='serpapi':return []
                if name=='ddgs':return [{'title':'result','url':'https://example.com/','snippet':'evidence'}]
                raise AssertionError('Wikipedia must not run after success')
            return run
        chain=tuple((name,provider(name)) for name in ('deepseek','serpapi','ddgs','wikipedia'))
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'fake','SERPAPI_API_KEY':'fake'},clear=True),patch.object(service,'SEARCH_PROVIDERS',chain):
            result=service.RealExternalTools().execute(ToolRequest('t','s','a','agent','search',{'query':'HKUST'}),None)
        self.assertEqual(calls,['deepseek','serpapi','ddgs'])
        self.assertEqual(result.data['provider'],'ddgs')
        self.assertEqual([x['provider'] for x in result.data['attempts']],['deepseek','serpapi'])

    def test_missing_and_blank_keys_skip_paid_sources(self):
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':' ','SERPAPI_API_KEY':''},clear=True):
            self.assertEqual([name for name,_ in service.RealExternalTools()._search_providers],['ddgs','wikipedia'])

    def test_existing_deepseek_function_uses_expected_endpoint_and_parser(self):
        response=MagicMock();response.__enter__.return_value=response
        response.read.return_value=json.dumps({'results':[{'title':'valid','url':'https://example.com/','summary':'summary'},{'title':'missing-url'}]}).encode()
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'fake'},clear=True),patch.object(service.urllib.request,'urlopen',return_value=response) as http:
            rows=service._search_deepseek('HKUST',2)
        self.assertEqual(rows,[{'title':'valid','url':'https://example.com/','snippet':'summary'}])
        request=http.call_args.args[0]
        self.assertEqual(request.full_url,'https://api.deepseek.com/v1/tools/search')
        self.assertEqual(json.loads(request.data),{'query':'HKUST','count':2})


if __name__=='__main__':unittest.main()
