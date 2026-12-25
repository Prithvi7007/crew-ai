"""Extended evidence cannot hide mixed answer-affecting mode completions."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from scripts.live_model_contract import (cursor,evidence_since,install_observer,mode_audit_since)

MODEL='fixture-model.gguf'
RECALL={'type':'object','properties':{'answer':{'type':'string'},'items':{'type':'array'}},
        'required':['answer','items']}
MAINTENANCE={'type':'object','properties':{'summary':{'type':'string'}},'required':['summary']}
UNKNOWN={'type':'object','properties':{'translation':{'type':'string'}},'required':['translation']}


class ModeAuditTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.trace=Path(temp.name)/'trace'
        async def payload(think,schema=None,model=MODEL):
            row={'model':model,'chat_template_kwargs':{'enable_thinking':think},
                 'messages':[{'role':'user','content':'private data'}]}
            if schema is not None:
                row['response_format']={'type':'json_schema','schema':schema}
            return row
        async def events(done=True):
            yield {'message':{'content':'private answer'}}
            if done:yield {'done':True}
        self.backend=SimpleNamespace(payload=payload,events=events)

    def observe(self,items,extended=True):
        install_observer(self.backend,self.trace,MODEL,track_modes=extended,
            maintenance_schemas=(MAINTENANCE,),answer_review_schemas=(RECALL,))
        async def run():
            for think,schema,done,model in items:
                await self.backend.payload(think,schema,model)
                async for _ in self.backend.events(done):pass
        asyncio.run(run())

    def test_standard_recall_review_changes_effective_smart_mode(self):
        self.observe([(True,None,True,MODEL),(False,RECALL,True,MODEL)])
        legacy=evidence_since(self.trace,0,True)
        self.assertEqual(legacy['completed_requests'],1)
        audit=mode_audit_since(self.trace,0,True)
        self.assertTrue(audit['model_verified'])
        self.assertFalse(audit['mode_verified'])
        self.assertEqual(audit['answer_affecting_mode_mismatches'],1)
        self.assertEqual(audit['roles']['answer_review']['opposite'],1)
        self.assertNotIn('private',self.trace.read_text())

    def test_matching_review_and_known_maintenance_are_compatible(self):
        self.observe([(True,None,True,MODEL),(False,MAINTENANCE,True,MODEL),(True,RECALL,True,MODEL)])
        audit=mode_audit_since(self.trace,0,True)
        self.assertTrue(audit['mode_verified'])
        self.assertEqual(audit['roles']['maintenance']['opposite'],1)
        self.assertEqual(audit['answer_affecting_mode_mismatches'],0)
        self.assertEqual(audit['roles']['answer_review']['matching'],1)

    def test_unknown_opposite_structured_mode_is_not_silently_maintenance(self):
        self.observe([(True,None,True,MODEL),(False,UNKNOWN,True,MODEL)])
        audit=mode_audit_since(self.trace,0,True)
        self.assertFalse(audit['mode_verified'])
        self.assertEqual(audit['unclassified_mode_mismatches'],1)

    def test_wrong_model_and_only_maintenance_do_not_establish_answer_mode(self):
        self.observe([(True,MAINTENANCE,True,MODEL),(True,None,True,'wrong.gguf')])
        audit=mode_audit_since(self.trace,0,True)
        self.assertEqual(audit['actual_completed_requests'],1)
        self.assertEqual(audit['wrong_model_completed_requests'],1)
        self.assertFalse(audit['model_verified']);self.assertFalse(audit['mode_verified'])

    def test_only_opposite_mode_still_proves_actual_model_not_requested_mode(self):
        self.observe([(False,None,True,MODEL)])
        with self.assertRaises(ValueError):evidence_since(self.trace,0,True)
        audit=mode_audit_since(self.trace,0,True)
        self.assertTrue(audit['model_verified']);self.assertFalse(audit['mode_verified'])

    def test_legacy_receipts_unchanged_and_no_false_strict_pass(self):
        self.observe([(True,None,True,MODEL)],extended=False)
        self.assertEqual(evidence_since(self.trace,0,True)['completed_requests'],1)
        audit=mode_audit_since(self.trace,0,True)
        self.assertFalse(audit['extended_trace']);self.assertFalse(audit['mode_verified'])

    def test_incomplete_response_not_recorded(self):
        self.observe([(True,None,True,MODEL),(False,RECALL,False,MODEL)])
        audit=mode_audit_since(self.trace,0,True)
        self.assertTrue(audit['mode_verified'])
        self.assertEqual(audit['actual_completed_requests'],1)
        self.assertFalse(mode_audit_since(self.trace,cursor(self.trace),True)['model_verified'])

    def test_invalid_role_rejected(self):
        self.observe([(True,None,True,MODEL)])
        row=json.loads(self.trace.read_text());row['mode_role']=[]
        self.trace.write_text(json.dumps(row)+'\n')
        with self.assertRaises(ValueError):mode_audit_since(self.trace,0,True)


if __name__=='__main__':unittest.main()
