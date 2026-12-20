"""The browser harness must never route a request outside its test origin."""
import unittest
from pathlib import Path


class BrowserDriverTests(unittest.TestCase):
    def test_harness_compiles(self):
        path=Path(__file__).resolve().parents[1]/'scripts'/'engine_v2_browser_acceptance.py'
        compile(path.read_text(),str(path),'exec')

    def test_only_exact_test_origin_is_forwarded(self):
        from scripts.engine_v2_browser_acceptance import gateway_path
        self.assertEqual(gateway_path('https://testserver/api/runs?compact=true'),'/api/runs?compact=true')
        for url in ('http://testserver/api','https://testserver.evil/api','https://testserver:443/api',
                    'https://testserver@evil/api','https://testserver//evil/api','http://127.0.0.1:8777/mcp','https://example.com'):
            with self.subTest(url=url):
                self.assertIsNone(gateway_path(url))

    def test_external_probe_is_fixed_to_safe_read(self):
        from scripts.engine_v2_bridge_acceptance import TOOL,ARGUMENTS
        self.assertEqual(TOOL,'crew_repo_status')
        self.assertEqual(ARGUMENTS,{'repository':'crew-ai'})
        path=Path(__file__).resolve().parents[1]/'scripts'/'engine_v2_bridge_acceptance.py'
        compile(path.read_text(),str(path),'exec')
