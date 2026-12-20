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


class MutationGateTests(unittest.TestCase):
    """A successful read is not evidence that a pending mutation ran."""
    @staticmethod
    def check_gate(calls,rows,mutations=0,value=None):
        from scripts.engine_v2_acceptance import verify_pending_write
        return verify_pending_write({'operation_id':'v2-1-1','tool_name':'write_probe',
                                     'state':'pending'},calls,rows,
                                    {'mutations':mutations,'value':value},'synthetic-read-code')

    @staticmethod
    def read_receipt(operation='v2-1-0',state='completed'):
        import json
        return {'operation':operation,'state':state,
                'result_json':json.dumps({'kind':'mcp','result':{'content':[{'type':'text','text':'synthetic-read-code'}],
                    'structuredContent':None,'isError':False}})}

    def test_read_receipt_before_pending_write_is_safe(self):
        self.check_gate([('read_probe',{})],[self.read_receipt()])

    def test_pending_mutation_claim_fails_even_without_mutation(self):
        with self.assertRaises(AssertionError):
            self.check_gate([('read_probe',{})],[self.read_receipt('v2-1-1')])

    def test_mutation_dispatch_fails_even_without_ledger(self):
        with self.assertRaises(AssertionError):
            self.check_gate([('write_probe',{'value':'phase6-test'})],[],1,'phase6-test')

    def test_unacknowledged_read_fails(self):
        with self.assertRaises(AssertionError):
            self.check_gate([('read_probe',{})],[self.read_receipt(state='started')])

    def test_missing_read_receipt_fails(self):
        with self.assertRaises(AssertionError):
            self.check_gate([('read_probe',{})],[])

    def test_wrong_read_result_fails(self):
        row=self.read_receipt()
        row['result_json']=row['result_json'].replace('synthetic-read-code','unexpected-code')
        with self.assertRaises(AssertionError):
            self.check_gate([('read_probe',{})],[row])

    def test_completed_write_preserves_read_and_matches_exact_approval(self):
        from scripts.engine_v2_acceptance import verify_completed_write
        read=self.read_receipt()
        write=self.read_receipt('v2-1-1')
        write['result_json']=write['result_json'].replace('synthetic-read-code','synthetic-write-code')
        args=({'operation_id':'v2-1-1'},[('read_probe',{}),('write_probe',{'value':'phase6-test'})],
              [read,write],{'mutations':1,'value':'phase6-test'},'synthetic-read-code','synthetic-write-code')
        verify_completed_write(*args)
        wrong=list(args)
        wrong[0]={'operation_id':'v2-1-0'}
        with self.assertRaises(AssertionError):
            verify_completed_write(*wrong)
        repeated=list(args)
        repeated[1]=args[1]+[('write_probe',{'value':'phase6-test'})]
        with self.assertRaises(AssertionError):
            verify_completed_write(*repeated)
