"""Final operation reporting uses durable state, not model-selected prose."""
import json
import sqlite3
import unittest

import agent_ledger
import answer_grounding as grounding
from engine_v2 import approval_store, operations
from engine_v2.catalog import model_alias


class OperationProjection(unittest.TestCase):
    def setUp(self):
        self.c=sqlite3.connect(':memory:')
        self.c.row_factory=sqlite3.Row
        self.addCleanup(self.c.close)
        self.c.executescript("CREATE TABLE projects(id TEXT PRIMARY KEY);"
            "INSERT INTO projects VALUES ('personal'),('other');"
            "CREATE TABLE analysis_runs(id TEXT PRIMARY KEY,project_id TEXT);"
            "INSERT INTO analysis_runs VALUES ('run','personal'),('other-run','other');")
        approval_store.schema(self.c)
        agent_ledger.schema(self.c)
        self.source={'kind':'mcp','label':'M1','name':'lookup','url':'','text':json.dumps(
            {'isError':False,'content':[{'type':'text','text':'READ-a1'}]})}
        self.evidence={'sources':[self.source],'tool_receipts':[],'verification':{}}

    def write(self, op='write-1', run='run', project='personal', state='completed',
              result=None, name='update_record', label='M2'):
        if result is None:
            result={'isError':False,'content':[{'type':'text','text':'WRITE-b2'}],
                    'structuredContent':None}
        args={'value':'requested'}
        bind={'server_id':'provider','tool_name':name,'schema_digest':'1'*64,
              'grant_revision':'g1','connector_revision':'c1'}
        row=approval_store.ensure_pending(self.c,run_id=run,project_id=project,
            operation_id=op,arguments=args,**bind)
        if state=='rejected':
            approval_store.decide(self.c,run,project,op,row['digest'],False)
            return
        if state=='pending':return
        approval_store.decide(self.c,run,project,op,row['digest'],True)
        if state=='approved':return
        approval_store.claim(self.c,run,project,op,row['digest'])
        agent_ledger.claim(self.c,run,op,{'name':model_alias(bind['server_id'],name),
                                        'binding':bind,'arguments':args})
        if state=='unknown':
            approval_store.mark_unknown(self.c,run)
            return
        raw={'kind':'mcp','risk':'approval_required',**bind,
             'fingerprint':operations.call_fingerprint(bind['server_id'],name,args),
             'result':result}
        agent_ledger.complete(self.c,run,op,raw)
        approval_store.complete(self.c,run,project,op,result)
        if not result.get('isError'):
            self.evidence['sources'].append({'label':label,'kind':'mcp','name':name,
                'url':'','text':json.dumps(result)})
        self.evidence['tool_receipts'].append({**raw,'operation_id':op,
            'status':'error' if result.get('isError') else 'provider_acknowledged',
            **({} if result.get('isError') else {'label':label})})

    def publish(self):
        review=grounding.checked_useful_review({'sections':[
            {'text':'Read result: READ-a1.','sources':['M1']}],'next_read':''},
            grounding.evidence_packet(grounding.source_views(self.evidence['sources'])))
        self.evidence['grounding_review']={**review,'method':'structured_source_sections',
                                           'status':'source_anchors_checked'}
        # Public final-response seam. Before the new contract, the checked
        # read-only answer was returned, losing the actual write receipt.
        from engine_v2 import operation_projection
        return operation_projection.publish(self.c,'run','personal',review['answer'],self.evidence)

    def test_model_omits_write_receipt_but_backend_preserves_it(self):
        self.write()
        answer,evidence=self.publish()
        self.assertIn('READ-a1',answer)
        self.assertIn('WRITE-b2',answer)
        display=evidence['operation_display']
        self.assertTrue(answer.endswith('\n\n'+display['report']))
        self.assertEqual(display['report_sha256'],evidence['operation_outcome_receipt']['report_sha256'])
        self.assertIs(display['review_required'],False)
        self.assertIn('external effect not independently verified',answer)
        self.assertEqual(evidence['operation_outcome_receipt']['rows'][0]['status'],'acknowledged')
        self.assertTrue(grounding.verify_section_receipt(answer,evidence['grounding_review'],evidence['sources']))
        self.assertTrue(any(a['quote']=='WRITE-b2' for a in evidence['grounding_review']['anchors']))
        self.assertFalse(grounding.verify_section_receipt(answer.replace('WRITE-b2','invented'),
            evidence['grounding_review'],evidence['sources']))

    def test_rejected_pending_approved_and_unknown_never_claim_success(self):
        for state in ('rejected','pending','approved','unknown'):
            self.write(op=state,state=state)
        answer,evidence=self.publish()
        states={row['operation_id']:row['status'] for row in evidence['operation_outcome_receipt']['rows']}
        self.assertEqual(states,{'rejected':'rejected','pending':'pending','approved':'approved','unknown':'unknown'})
        self.assertIs(evidence['operation_display']['review_required'],True)
        self.assertIn('Approval declined; no dispatch recorded',answer)
        self.assertIn('Outcome unknown; do not automatically retry',answer)
        self.assertNotIn('Provider acknowledged',answer)
        self.assertTrue(grounding.verify_section_receipt(answer,evidence['grounding_review'],evidence['sources']))

    def test_ledger_digest_or_approval_result_mismatch_fails_closed(self):
        self.write(op='digest')
        self.write(op='result',label='M3')
        self.c.execute("UPDATE tool_operations SET payload_sha256=? WHERE operation=?",('0'*64,'digest'))
        self.c.execute("UPDATE engine_v2_approvals SET result=? WHERE operation_id=?",
                       (json.dumps({'isError':False,'content':[]}), 'result'))
        answer,evidence=self.publish()
        self.assertTrue(all(row['status']=='unverified' for row in evidence['operation_outcome_receipt']['rows']))
        self.assertNotIn('WRITE-b2',answer)
        self.assertNotIn('Provider acknowledged',answer)

    def test_missing_checkpoint_source_keeps_ledger_ack_but_not_text(self):
        self.write()
        self.evidence['sources'].pop()
        answer,evidence=self.publish()
        self.assertIn('Provider acknowledged',answer)
        self.assertIn('No linked textual result is available',answer)
        self.assertNotIn('WRITE-b2',answer)
        self.assertIsNone(evidence['operation_outcome_receipt']['rows'][0]['source_label'])

    def test_scope_and_orphan_write_never_borrow_other_approval(self):
        from engine_v2 import operation_projection
        self.write(run='other-run',project='other')
        self.assertEqual(operation_projection.collect(self.c,'run','personal',self.evidence),[])
        self.assertEqual(operation_projection.collect(self.c,'other-run','personal',self.evidence),[])
        self.write(op='orphan',label='M3')
        self.c.execute("DELETE FROM engine_v2_approvals WHERE operation_id='orphan'")
        answer,evidence=self.publish()
        self.assertEqual([r['status'] for r in evidence['operation_outcome_receipt']['rows']],['unverified'])
        self.assertNotIn('WRITE-b2',answer)
        self.assertNotIn('Provider acknowledged',answer)

    def test_provider_error_is_not_ack_or_verified_effect(self):
        self.write(result={'isError':True,'content':[{'type':'text','text':'failed'}]})
        answer,evidence=self.publish()
        self.assertIn('Provider returned an error; external effect not independently verified',answer)
        self.assertNotIn('Provider acknowledged',answer)
        self.assertEqual(evidence['operation_outcome_receipt']['rows'][0]['status'],'provider_error')

    def test_untrusted_markup_credentials_links_and_complex_results_stay_in_sources(self):
        samples=[
            {'content':[{'type':'text','text':'secret: abcxyz'}]},
            {'content':[{'type':'text','text':'https://private.example/file?auth=123'}]},
            {'content':[{'type':'text','text':'<script>bad()</script>'}]},
            {'content':[{'type':'text','text':'s'*500}]},
            {'content':[{'type':'text','text':'complex data'}],'structuredContent':{'key':'private'}},
        ]
        for n,result in enumerate(samples):
            self.write(op='complex-'+str(n),label='M'+str(n+2),result={'isError':False,**result})
        answer,evidence=self.publish()
        self.assertNotIn('Returned text:',answer)
        for sample in samples:self.assertNotIn(sample['content'][0]['text'],answer)
        self.assertEqual(answer.count('See the source for returned details.'),len(samples))
        self.assertTrue(grounding.verify_section_receipt(answer,evidence['grounding_review'],evidence['sources']))

    def test_artifact_and_operation_receipt_proofs_compose(self):
        from engine_v2 import operation_projection
        import response_contract
        self.write()
        review=grounding.checked_useful_review({'sections':[
            {'text':'Read result: READ-a1.','sources':['M1']}],'next_read':''},
            grounding.evidence_packet(grounding.source_views(self.evidence['sources'])))
        report,receipt=response_contract.artifact_status_report(
            [{'artifact_id':'a'*64,'filename':'report.csv','lifecycle':'ready',
              'byte_size':17,'sha256':'b'*64}])
        self.evidence['grounding_review']={**review,'method':'structured_source_sections',
                                           'artifact_status_receipt':receipt}
        answer,evidence=operation_projection.publish(self.c,'run','personal',
            review['answer']+'\n\n'+report,self.evidence)
        self.assertIn('Downloadable: `report.csv`',answer)
        self.assertIn('WRITE-b2',answer)
        self.assertTrue(grounding.verify_section_receipt(answer,evidence['grounding_review'],evidence['sources']))
        updated=[dict(s) for s in evidence['sources']]
        updated[1]['text']=updated[1]['text'].replace('WRITE-b2','changed')
        self.assertFalse(grounding.verify_section_receipt(answer,evidence['grounding_review'],updated))

    def test_no_operation_no_extra_report(self):
        from engine_v2 import operation_projection
        answer,evidence=operation_projection.publish(self.c,'run','personal','Hello',self.evidence)
        self.assertEqual(answer,'Hello')
        self.assertNotIn('operation_outcome_receipt',evidence)

    def test_bound_monitored_job_state_is_preserved_without_claiming_external_effect(self):
        self.write(result={'isError':False,'content':[],
                           'structuredContent':{'job_id':'jobabc','state':'queued'}})
        def monitor(op,job,state,server='provider'):
            bind={'server_id':server,'tool_name':'check_status','schema_digest':'2'*64,
                  'connector_revision':'c1','grant_revision':'g1'}
            args={'job_id':job}
            agent_ledger.claim(self.c,'run',op,{'name':model_alias(server,'check_status'),
                                                'binding':bind,'arguments':args})
            agent_ledger.complete(self.c,'run',op,{'kind':'mcp','risk':'read',**bind,
                'fingerprint':operations.call_fingerprint(server,'check_status',args),
                'monitor_job_id':job,'result':{'isError':False,'content':[],
                    'structuredContent':{'job_id':job,'state':state}}})
        _,pending=self.publish()
        self.assertEqual(pending['operation_outcome_receipt']['rows'][0]['job']['state'],'queued')
        self.assertIs(pending['operation_display']['review_required'],True)
        monitor('terminal','jobabc','succeeded')
        monitor('stale','jobabc','running')
        monitor('other','otherjob','failed')
        monitor('wrong-server','jobabc','failed',server='other-server')
        answer,evidence=self.publish()
        self.assertIn('Provider job jobabc: succeeded',answer)
        self.assertIs(evidence['operation_display']['review_required'],False)
        self.assertNotIn('otherjob',answer)
        self.assertIn('external effect not independently verified',answer)
        self.assertTrue(grounding.verify_section_receipt(answer,evidence['grounding_review'],evidence['sources']))
