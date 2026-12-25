"""Opt-in consolidated dependency/runtime acceptance using synthetic fixtures."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import unittest


class AcceptanceDriverTests(unittest.TestCase):
    def test_retired_bridge_flag_fails_before_product_connection(self):
        root=Path(__file__).resolve().parents[1]
        result=subprocess.run([sys.executable,str(root/'scripts/engine_v2_acceptance.py'),'--bridge-read'],
                              cwd=root,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=10)
        self.assertEqual(result.returncode,2,result.stdout)
        self.assertIn('In-product Development Bridge acceptance is retired',result.stdout)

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


    @unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('mcp','jsonschema','referencing','langgraph')),
                         'Combined Engine V2 runtime dependencies not installed')
    def test_scripted_model_omits_durable_write_result(self):
        root=Path(__file__).resolve().parents[1]
        result=subprocess.run([sys.executable,str(root/'scripts/engine_v2_acceptance.py'),
                               '--omit-write-in-synthesis'],
                              cwd=root,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=150)
        self.assertEqual(result.returncode,0,result.stdout)
        self.assertIn('ENGINE_V2_ACCEPTANCE PASS mode=scripted-model/synthetic-connector',result.stdout)
        self.assertIn('"effect_verified": true',result.stdout)
        self.assertIn('"answer_contains_receipt": true',result.stdout)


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

class LiveModelTraceTests(unittest.TestCase):
    def test_trace_reports_offered_and_selected_without_secrets(self):
        from scripts.engine_v2_acceptance import describe_model_result
        trace=describe_model_result(
            {'text':'READ-secret and password-secret', 'done_reason':'tool_calls',
             'tool_calls':[{'function':{'name':'fixture_write','arguments':{'value':'phase6-test'}}}]},
            [{'function':{'name':'fixture_write'}},{'function':{'name':'fixture_read'}}],
            ('READ-secret','password-secret'))
        self.assertEqual(trace['offered'],['fixture_write','fixture_read'])
        self.assertEqual(trace['selected'],[{'name':'fixture_write','argument_keys':['value'],
                                            'matches_write_args':True,'matches_read_args':False}])
        self.assertEqual(trace['done_reason'],'tool_calls')
        self.assertNotIn('secret',str(trace))

    def test_trace_distinguishes_no_call_and_malformed_arguments(self):
        from scripts.engine_v2_acceptance import describe_model_result
        trace=describe_model_result({'text':'No call','done_reason':'stop'},[],())
        self.assertEqual(trace['selected'],[])
        trace=describe_model_result({'tool_calls':[{'function':{'name':'fixture_write','arguments':'invalid'}}]},[],())
        self.assertIsNone(trace['selected'][0]['argument_keys'])
        self.assertFalse(trace['selected'][0]['matches_write_args'])
