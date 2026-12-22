import json
import unittest
from types import SimpleNamespace
from engine_v2 import operations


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
        view=[reviewed('job_status'),reviewed('release_execute','approval_required')]
        contract=operations.contract('Call job_status for job abc. Do not invoke release_execute.',view)
        self.assertEqual([x['name'] for x in contract['required']],['job_status'])
        self.assertTrue(operations.missing(contract,{}))
        result=receipt('job_status',{'id':'abc','kind':'release','state':'running'})
        self.assertFalse(operations.missing(contract,{'tool_receipts':[result]}))

    def test_explanation_does_not_request_mutation(self):
        view=[reviewed('release_execute','approval_required')]
        self.assertFalse(operations.contract('Explain how release_execute works without calling it.',view)['requires_live'])

    def test_explicit_write_not_satisfied_by_read(self):
        contract=operations.contract('Invoke the native MCP tool release_execute now.',[reviewed('release_execute','approval_required')])
        self.assertTrue(operations.missing(contract,{'tool_receipts':[receipt('job_status',{'id':'abc','kind':'release','state':'running'})]}))
        self.assertTrue(contract['allows_action'])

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
        self.assertTrue(operations.wants_monitor('Invoke release',{'monitor':True},False))
        self.assertFalse(operations.wants_monitor('Invoke release and do not wait',{'monitor':True},False))

    def test_read_contract_does_not_enable_action(self):
        plan=operations.contract('Call job_status for release job, do not deploy.',[reviewed('job_status')])
        self.assertTrue(plan['requires_live'])
        self.assertFalse(plan['allows_action'])
        self.assertTrue(operations.contract('Use Developer BOX to create a workspace.',[],connector_names=['developer-box'])['allows_action'])
        self.assertIsNone(operations.job_snapshot({'structuredContent':{'id':'abc','kind':'release','state':[]}}))

    def test_named_connector_receipt_scope_and_malformed_status(self):
        plan=operations.contract('Use Developer BOX to create a workspace.',[],connector_names={'developer-box':['box']})
        unrelated=receipt('project_create',{'id':'abc','kind':'create','state':'succeeded'},risk='approval_required',server='other')
        self.assertTrue(operations.missing(plan,{'tool_receipts':[unrelated]}))
        mixed=operations.contract('Use Developer BOX to create a workspace and call job_status.',[reviewed('job_status',server='box')],connector_names={'developer-box':['box']})
        self.assertTrue(mixed['allows_action']);self.assertTrue(mixed['broad_action'])
        plan=operations.contract('Call job_status for job_id abc.',[reviewed('job_status')])
        invalid=receipt('job_status',{'ok':True})
        self.assertTrue(operations.missing(plan,{'tool_receipts':[invalid]}))
        good=receipt('job_status',{'id':'abc','kind':'release','state':'succeeded'})
        self.assertIn('abc',operations.exact_report(plan,{'tool_receipts':[good,unrelated]}))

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
