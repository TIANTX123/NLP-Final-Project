"""Offline configuration tests: no real secrets or paid API calls."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agents import llm_client
from external_tools.service import RealExternalTools


class SearchEnvTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name);(self.root/'agents').mkdir()
        for context in (patch.object(llm_client,'__file__',str(self.root/'agents'/'llm_client.py')),
                        patch.object(llm_client,'_ENV_LOADED',False),patch.dict(os.environ,{},clear=True),
                        patch('urllib.request.urlopen',side_effect=AssertionError('Configuration must not access the network'))):
            context.start();self.addCleanup(context.stop)

    def root_env(self,text):(self.root/'.env').write_text(text,encoding='utf8')
    def agent_env(self,text):(self.root/'agents'/'.env').write_text(text,encoding='utf8')

    def test_root_key_enables_serpapi_before_fallbacks(self):
        self.root_env('DEEPSEEK_API_KEY=fake-model-key\nSERPAPI_API_KEY=fake-search-key\n')
        client=llm_client.DeepSeekClient.from_env()
        self.assertEqual(client.api_key,'fake-model-key')
        self.assertEqual([name for name,_ in RealExternalTools()._search_providers],['deepseek','serpapi','ddgs','wikipedia'])

    def test_agents_model_settings_do_not_hide_root_search_key(self):
        self.agent_env('DEEPSEEK_API_KEY=fake-agent-model\n')
        self.root_env('DEEPSEEK_API_KEY=fake-root-model\nSERPAPI_API_KEY=fake-root-search\n')
        llm_client.load_local_env()
        self.assertEqual(os.environ['DEEPSEEK_API_KEY'],'fake-agent-model')
        self.assertEqual(os.environ['SERPAPI_API_KEY'],'fake-root-search')

    def test_existing_process_then_agents_file_have_priority(self):
        self.agent_env('SERPAPI_API_KEY=fake-agent-search\nDEEPSEEK_API_KEY=fake-agent-model\n')
        self.root_env('SERPAPI_API_KEY=fake-root-search\nDEEPSEEK_API_KEY=fake-root-model\n')
        os.environ['SERPAPI_API_KEY']='fake-shell-search'
        llm_client.load_local_env()
        self.assertEqual(os.environ['SERPAPI_API_KEY'],'fake-shell-search')
        self.assertEqual(os.environ['DEEPSEEK_API_KEY'],'fake-agent-model')

    def test_blank_key_in_agents_file_allows_root_fallback(self):
        self.agent_env('SERPAPI_API_KEY=\n');self.root_env('SERPAPI_API_KEY=fake-root-search\n')
        llm_client.load_local_env()
        self.assertEqual(os.environ['SERPAPI_API_KEY'],'fake-root-search')

    def test_unconfigured_search_and_unrelated_variables_are_unchanged(self):
        self.root_env('DEEPSEEK_API_KEY=fake-model\nSERPAPI_API_KEY=\nUNRELATED_SECRET=not-loaded\n')
        llm_client.load_local_env()
        self.assertNotIn('UNRELATED_SECRET',os.environ)
        self.assertEqual([name for name,_ in RealExternalTools()._search_providers],['deepseek','ddgs','wikipedia'])


if __name__=='__main__':unittest.main()
