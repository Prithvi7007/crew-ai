"""Receipt-level regression for model-planned operations, independent of MCP vendors."""
import unittest
from engine_v2 import operations


class AdaptiveReceiptTests(unittest.TestCase):
    def test_only_exact_current_receipt_and_terminal_job_satisfy_planned_operation(self):
        sid='fixture'
        fingerprint=operations.call_fingerprint(sid,'inspect',{'resource_id':'wanted'})
        other=operations.call_fingerprint(sid,'inspect',{'resource_id':'other'})
        need={'server':sid,'name':'inspect','risk':'read','fingerprint':fingerprint,'terminal':True}
        plan={'requires_live':True,'required':[need]}
        def receipt(fp, data, name='inspect'):
            return {'kind':'mcp','status':'returned','server_id':sid,'tool_name':name,
                    'risk':'read','label':'M1','fingerprint':fp,'result':{'structuredContent':data}}
        wrong=receipt(other,{'id':'other'})
        self.assertEqual(operations.missing(plan,{'tool_receipts':[wrong]}),['inspect'])
        queued=receipt(fingerprint,{'id':'j1','kind':'scan','state':'queued'})
        self.assertEqual(operations.missing(plan,{'tool_receipts':[queued]}),['inspect'])
        failed=receipt('poll',{'id':'j1','kind':'scan','state':'failed'},'job_status')
        self.assertEqual(operations.missing(plan,{'tool_receipts':[queued,failed]}),['inspect'])
        succeeded=receipt('poll',{'id':'j1','kind':'scan','state':'succeeded'},'job_status')
        self.assertEqual(operations.missing(plan,{'tool_receipts':[queued,succeeded]}),[])



from types import SimpleNamespace
from engine_v2 import adaptive


try:
    from engine_v2.catalog import schema_validator
except ImportError:
    schema_validator=None


@unittest.skipIf(schema_validator is None, "Full MCP schema validation runtime unavailable; required in SDK gate")
class AdaptivePlanTests(unittest.TestCase):
    def tool(self, name, risk='read'):
        row=SimpleNamespace(alias=name,server_id='generic',name=name,schema_digest='digest',
                            input_schema={'type':'object','properties':{'resource_id':{'type':'string'}},
                                          'required':['resource_id'],'additionalProperties':False})
        return SimpleNamespace(tool=row,grant=SimpleNamespace(risk=risk,revision='grant'),connection_revision='conn')

    def proposal(self):
        return {'steps':[
            {'id':'a','goal':'Inspect source','alias':'inspect','arguments':{'resource_id':'w'},'depends_on':[]},
            {'id':'b','goal':'Verify evidence','alias':'verify','arguments':None,'depends_on':['a']}]}

    def test_dependency_and_exact_receipt_progress(self):
        catalog={n:self.tool(n) for n in ('inspect','verify')}
        plan=adaptive.validate(self.proposal(),catalog)
        self.assertEqual(adaptive.next_step(plan,{})['id'],'a')
        first=plan['steps'][0];first['operation_id']='op-a'
        receipt={'kind':'mcp','status':'returned','server_id':'generic','tool_name':'inspect',
                 'fingerprint':first['fingerprint'],'operation_id':'op-a','label':'M1','result':{'structuredContent':{'id':'w'}}}
        evidence={'tool_receipts':[receipt]}
        self.assertEqual(adaptive.next_step(plan,evidence)['id'],'b')
        self.assertFalse(adaptive.summary(plan,evidence)['complete'])
        self.assertIn('Verify evidence: **pending**',adaptive.report(plan,evidence))
        plan['steps'][1]=adaptive.bind(plan['steps'][1],catalog['verify'],{'resource_id':'w'})
        plan['steps'][1]['operation_id']='op-b'
        second={**receipt,'operation_id':'op-b','tool_name':'verify','fingerprint':plan['steps'][1]['fingerprint'],'label':'M2'}
        self.assertTrue(adaptive.summary(plan,{'tool_receipts':[receipt,second]})['complete'])

    def test_invalid_or_unreviewed_plan_cannot_be_dispatched(self):
        catalog={n:self.tool(n) for n in ('inspect','verify')}
        bad=self.proposal();bad['steps'][0]['depends_on']=['b']
        with self.assertRaises(ValueError):adaptive.validate(bad,catalog)
        bad=self.proposal();bad['steps'][1]['alias']='unreviewed'
        with self.assertRaises(ValueError):adaptive.validate(bad,catalog)
        with self.assertRaises(ValueError):adaptive.validate(self.proposal(),catalog,[{'server':'generic','name':'missing'}])
        with self.assertRaises(ValueError):adaptive.validate(self.proposal(),catalog,goals={'a':'Inspect','b':'Verify','c':'Export'})
        plan=adaptive.validate(self.proposal(),catalog,goals={'a':'Actual inspect goal','b':'Verify'})
        self.assertEqual(plan['steps'][0]['goal'],'Actual inspect goal')

    def test_pending_and_failed_job_never_complete_and_cross_connector_status_not_used(self):
        catalog={'inspect':self.tool('inspect'),'verify':self.tool('verify')}
        plan=adaptive.validate(self.proposal(),catalog)
        step=plan['steps'][0];step['operation_id']='op-a'
        pending={'kind':'mcp','status':'returned','server_id':'generic','tool_name':'inspect',
                 'fingerprint':step['fingerprint'],'operation_id':'op-a','label':'M1',
                 'result':{'structuredContent':{'id':'job','kind':'scan','state':'queued'}}}
        cross={**pending,'server_id':'other','tool_name':'job_status','label':'M2',
               'result':{'structuredContent':{'id':'job','kind':'scan','state':'succeeded'}}}
        evidence={'tool_receipts':[pending,cross]}
        self.assertEqual(adaptive.statuses(plan,evidence)['a']['state'],'waiting')
        self.assertIsNone(adaptive.next_step(plan,evidence))
        failed={**cross,'server_id':'generic','result':{'structuredContent':{'id':'job','kind':'scan','state':'failed'}}}
        self.assertEqual(adaptive.statuses(plan,{'tool_receipts':[pending,failed]})['a']['state'],'failed')


class AdaptiveRetryTests(unittest.TestCase):
    def test_failed_mutation_reeligible_only_after_authorized_prerequisite_succeeds(self):
        step={'id':'publish','server':'provider','name':'change','fingerprint':'fp','risk':'approval_required'}
        plan={'attempts':[{'goal':'publish','fingerprint':'fp','operation_id':'original'}]}
        error={'kind':'mcp','server_id':'provider','tool_name':'change','fingerprint':'fp',
               'operation_id':'original','status':'error','risk':'approval_required','result':{'isError':True}}
        other={'kind':'mcp','server_id':'other','tool_name':'prereq','fingerprint':'next',
               'operation_id':'second','status':'provider_acknowledged','risk':'approval_required',
               'label':'M1','result':{'isError':False,'structuredContent':{'ok':True}}}
        self.assertFalse(adaptive.eligible_attempt(step,plan,{'tool_receipts':[error]}))
        self.assertFalse(adaptive.eligible_attempt(step,plan,{'tool_receipts':[error,other]}))
        repaired={**other,'server_id':'provider'}
        self.assertTrue(adaptive.eligible_attempt(step,plan,{'tool_receipts':[error,repaired]}))
        self.assertFalse(adaptive.eligible_attempt(step,plan,{'tool_receipts':[repaired]}))
        self.assertFalse(adaptive.eligible_attempt(step,plan,{'tool_receipts':[error,repaired],
            'external_attempts':[{'fingerprint':'fp','status':'blocked','reason':'User rejected this operation'}]}))

if __name__=='__main__':unittest.main()
