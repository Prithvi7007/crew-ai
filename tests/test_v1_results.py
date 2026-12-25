"""Canonical result envelope uses durable receipts, never provider prose."""
import unittest
from datetime import datetime,timezone
from crew_core.contracts import Scope
from result_envelope import normalize_result

scope=Scope(profile_id='primary',project_id='personal',actor_id='actor',permission_version='review')
receipt={'kind':'mcp','server_id':'server','tool_name':'export','risk':'approval_required',
         'schema_digest':'1'*64,'connector_revision':'connector','grant_revision':'grant',
         'result':{'content':[{'type':'text','text':'Successfully finished'}],'isError':False}}
observed=datetime.now(timezone.utc)

class ResultTests(unittest.TestCase):
    def test_ack_not_verified(self):
        envelope=normalize_result(scope,'run','op',receipt,'completed',observed)
        self.assertEqual(envelope.status,'acknowledged')
        self.assertIsNone(envelope.complete)
        self.assertEqual(envelope.raw_receipt.scope,scope)
        self.assertEqual(envelope.operation_id,'op')

    def test_partial_and_malformed_results_not_success(self):
        for status,result,expected in [('started',receipt['result'],'unknown'),
            ('completed',{'isError':True,'content':[]},'error'),
            ('read_failed',{'diagnostic':'timeout'},'unknown'),
            ('completed',{'text':'all done'},'error')]:
            with self.subTest(status=status,result=result):
                envelope=normalize_result(scope,'run','op',{**receipt,'result':result},status,observed)
                self.assertEqual(envelope.status,expected)

    def test_read_returned_not_job_success(self):
        raw={**receipt,'risk':'read','result':{'content':[],'isError':False,
           'structuredContent':{'job_id':'fake','state':'succeeded'}}}
        result=normalize_result(scope,'run','op',raw,'completed',observed)
        self.assertEqual(result.status,'read_returned')
        self.assertEqual(result.job_refs,())
        self.assertIsNone(result.complete)

    def test_scope_and_receipt_content_are_bound(self):
        one=normalize_result(scope,'run','op',receipt,'completed',observed)
        two=normalize_result(scope,'run','op',{**receipt,'result':{**receipt['result'],'content':[]}},'completed',observed)
        self.assertNotEqual(one.raw_hash,two.raw_hash)
        self.assertEqual(one.result_id,two.result_id)
        other=scope.model_copy(update={'project_id':'other'})
        self.assertNotEqual(normalize_result(other,'run','op',receipt,'completed',observed).result_id,one.result_id)
