"""Opt-in consolidated dependency/runtime acceptance using synthetic fixtures."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import unittest


class AcceptanceDriverTests(unittest.TestCase):
    def test_script_compiles(self):
        script=Path(__file__).resolve().parents[1]/'scripts/engine_v2_acceptance.py'
        compile(script.read_text(),str(script),'exec')

    @unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('mcp','jsonschema','referencing','langgraph')),
                         'Combined Engine V2 runtime dependencies not installed')
    def test_full_scripted_runtime(self):
        root=Path(__file__).resolve().parents[1]
        result=subprocess.run([sys.executable,str(root/'scripts/engine_v2_acceptance.py')],
                              cwd=root,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=150)
        self.assertEqual(result.returncode,0,result.stdout)
        self.assertIn('ENGINE_V2_ACCEPTANCE PASS mode=scripted-model/synthetic-connector',result.stdout)
