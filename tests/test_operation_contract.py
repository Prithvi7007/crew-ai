import json
import unittest
from types import SimpleNamespace
from engine_v2 import operations, adaptive


def reviewed(name,risk='read',server='s',schema=None):
    return SimpleNamespace(tool=SimpleNamespace(name=name,alias=name,server_id=server,
        input_schema=schema or {'type':'object'},schema_digest='schema'),
        grant=SimpleNamespace(risk=risk,revision='grant'),connection_revision='rev')


def receipt(name,job,*,risk='read',server='s',label='M1'):
    return {'kind':'mcp','tool_name':name,'tool':name,'risk':risk,'server_id':server,
        'status':'returned' if risk=='read' else 'provider_acknowledged','label':label,
        'result':{'content':[{'type':'text','text':json.dumps(job)}],'isError':False}}


class OperationContractTests(unittest.TestCase):
    def test_explicit_native_operation_requires_current_receipt(self):
        operation={'server':'s','name':'job_status','operation_id':'op','fingerprint':'fp',
                   'arguments':{'job_id':'abc'},'expects_job_snapshot':True}
        self.assertFalse(operations.exact_outcome(operation,{})[0])
        result={**receipt('job_status',{'id':'abc','kind':'release','state':'running'}),
                'operation_id':'op','fingerprint':'fp'}
        self.assertFalse(operations.exact_outcome(operation,{'tool_receipts':[result]})[0])
        terminal={**receipt('job_status',{'id':'abc','kind':'release','state':'succeeded'}),
                  'operation_id':'monitor','fingerprint':'poll'}
        self.assertTrue(operations.exact_outcome(operation,{'tool_receipts':[result,terminal]})[0])
        self.assertFalse(operations.exact_outcome(operation,{'tool_receipts':[terminal]})[0])

    def test_explanation_does_not_request_mutation(self):
        prompt='Explain how release_execute works without calling it.'
        view=[reviewed('release_execute','approval_required')]
        self.assertTrue(operations.discovery_needed(operations.catalog_mentions(prompt,view)))
        rows,coverage,_=adaptive.proposal_parts(prompt,{'objectives':[],
            'answer_requirements':[prompt],'scope':{'servers':[],'read_only':True,'wait_for_jobs':True}})
        self.assertEqual(rows,{'steps':[]})
        self.assertEqual(adaptive.named_objectives(coverage,view),{})

    def test_explicit_write_not_satisfied_by_read(self):
        step={'id':'g1','goal':'Release','server':'s','name':'release_execute','risk':'approval_required',
              'operation_id':'op','fingerprint':'fp','depends_on':[]}
        plan={'state':'active','steps':[step]}
        unrelated={**receipt('job_status',{'id':'abc','kind':'release','state':'succeeded'}),
                   'operation_id':'op','fingerprint':'fp'}
        self.assertFalse(adaptive.summary(plan,{'tool_receipts':[unrelated]})['complete'])
        self.assertFalse(operations.exact_outcome(step,{'tool_receipts':[unrelated]})[0])

    def test_actual_terminal_status_supersedes_queued_receipt(self):
        evidence={'tool_receipts':[receipt('release_execute',{'id':'abc','kind':'release','state':'queued'},risk='approval_required'),
            receipt('job_status',{'id':'abc','kind':'release','state':'failed','output':'Docker build failed'},label='M2')]}
        job=operations.jobs(evidence)[('s','abc')]
        self.assertEqual(job['state'],'failed')
        self.assertIn('failed',operations.report(evidence))
        self.assertIn('Docker build failed',operations.report(evidence))
        self.assertNotIn('queued',operations.report(evidence))

    def test_monitor_needs_exact_reviewed_read_schema_same_connector(self):
        schema={'type':'object','properties':{'job_id':{'type':'string'}},'required':['job_id']}
        good=reviewed('job_status',schema=schema)
        self.assertIs(operations.monitor_tool([good],'s'),good)
        self.assertIsNone(operations.monitor_tool([reviewed('job_status','approval_required',schema=schema)],'s'))
        self.assertIsNone(operations.monitor_tool([reviewed('job_status',server='other',schema=schema)],'s'))
        self.assertIsNone(operations.monitor_tool([good,reviewed('operation_status',schema=schema)],'s'))

    def test_only_pending_acknowledged_real_job_eligible_for_poll(self):
        active={'id':'abc','kind':'release','state':'running'}
        self.assertEqual(operations.job_snapshot(receipt('release_execute',active)['result'])['state'],'running')
        self.assertIsNone(operations.job_snapshot({'content':[{'type':'text','text':'running'}]}))
        self.assertIsNone(operations.job_snapshot({'isError':True,'structuredContent':active}))
        self.assertTrue(operations.wants_monitor({'monitor':True}))
        self.assertFalse(operations.wants_monitor({'monitor':True},wait_for_jobs=False))

    def test_catalog_reference_does_not_infer_action(self):
        view=[reviewed('job_status')]
        hints=operations.catalog_mentions('Call job_status for release job, do not deploy.',view)
        self.assertTrue(operations.discovery_needed(hints))
        self.assertNotIn('allows_action',hints)
        self.assertNotIn('required',hints)
        self.assertIsNone(operations.job_snapshot({'structuredContent':{'id':'abc','kind':'release','state':[]}}))

    def test_named_connector_receipt_scope_and_malformed_status(self):
        step={'id':'g1','goal':'Job result','server':'s','name':'job_status','risk':'read',
              'operation_id':'op','fingerprint':'fp','depends_on':[],
              'arguments':{'job_id':'abc'},'expects_job_snapshot':True}
        plan={'state':'active','steps':[step]}
        def bound(r):return {**r,'operation_id':'op','fingerprint':'fp'}
        unrelated=bound(receipt('job_status',{'id':'abc','kind':'release','state':'succeeded'},server='other'))
        invalid=bound(receipt('job_status',{'ok':True}))
        wrong=bound(receipt('job_status',{'id':'other','kind':'release','state':'succeeded'}))
        for r in [unrelated,invalid,wrong]:
            self.assertFalse(adaptive.summary(plan,{'tool_receipts':[r]})['complete'])
            self.assertFalse(operations.exact_outcome(step,{'tool_receipts':[r]})[0])
        good=bound(receipt('job_status',{'id':'abc','kind':'release','state':'succeeded'}))
        self.assertTrue(adaptive.summary(plan,{'tool_receipts':[good,unrelated]})['complete'])
        self.assertIn('abc',operations.explicit_report(step,{'tool_receipts':[good,unrelated]}))

    def test_monitoring_releases_inference_slot(self):
        import asyncio
        async def run():
            lock=asyncio.Lock();entry={}
            async with operations.InferenceLease(lock,entry) as lease:
                self.assertTrue(lock.locked())
                lease.park()
                self.assertFalse(entry['owns_slot'])
                async with lock:self.assertTrue(lock.locked())
                await lease.acquire()
                self.assertTrue(entry['owns_slot'])
            self.assertFalse(lock.locked())
        asyncio.run(run())

if __name__=='__main__':unittest.main()
