"""Receipt-level regression for model-planned operations, independent of MCP vendors."""
import unittest
from engine_v2 import operations


def plan_payload(rows=(), answers=(), scope=None):
    return {'objectives':list(rows),'answer_requirements':list(answers),
            'scope':scope or {'servers':[],'read_only':False,'wait_for_jobs':True}}


def objective(identity,source,goal=None,alias='',arguments=None,depends_on=()):
    return {'id':identity,'source':source,'goal':goal or source,'alias':alias,
            'arguments':arguments,'depends_on':list(depends_on)}


class AdaptiveReceiptTests(unittest.TestCase):
    def test_only_exact_current_receipt_and_terminal_job_satisfy_planned_operation(self):
        sid='fixture'
        fingerprint=operations.call_fingerprint(sid,'inspect',{'resource_id':'wanted'})
        other=operations.call_fingerprint(sid,'inspect',{'resource_id':'other'})
        need={'id':'g1','goal':'inspect','server':sid,'name':'inspect','risk':'read','fingerprint':fingerprint,'operation_id':'op','depends_on':[]}
        plan={'steps':[need],'state':'active'}
        def receipt(fp, data, name='inspect'):
            return {'kind':'mcp','status':'returned','server_id':sid,'tool_name':name,
                    'risk':'read','operation_id':'op' if name=='inspect' else 'monitor',
                    'label':'M1','fingerprint':fp,'result':{'structuredContent':data}}
        wrong=receipt(other,{'id':'other'})
        self.assertFalse(adaptive.summary(plan,{'tool_receipts':[wrong]})['complete'])
        queued=receipt(fingerprint,{'id':'j1','kind':'scan','state':'queued'})
        self.assertFalse(adaptive.summary(plan,{'tool_receipts':[queued]})['complete'])
        failed=receipt('poll',{'id':'j1','kind':'scan','state':'failed'},'job_status')
        self.assertFalse(adaptive.summary(plan,{'tool_receipts':[queued,failed]})['complete'])
        succeeded=receipt('poll',{'id':'j1','kind':'scan','state':'succeeded'},'job_status')
        self.assertTrue(adaptive.summary(plan,{'tool_receipts':[queued,succeeded]})['complete'])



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

    def test_full_request_plan_binds_every_objective_and_dependency(self):
        catalog={n:self.tool(n) for n in ('inspect','verify')}
        request='Inspect source and verify evidence'
        payload=plan_payload([
            objective('g1','Inspect source',alias='inspect',arguments={'resource_id':'w'}),
            objective('g2','verify evidence',alias='verify',depends_on=['g1'])])
        from jsonschema import validate
        validate(payload,adaptive.proposal_schema(catalog,['generic']))
        plan=adaptive.admit_proposal(request,payload,catalog,catalog.values(),[],['generic'])
        self.assertEqual([s['id'] for s in plan['steps']],['g1','g2'])
        self.assertEqual(plan['steps'][1]['depends_on'],['g1'])
        for bad in (plan_payload(payload['objectives'][:1]),plan_payload([*payload['objectives'],payload['objectives'][0]])):
            with self.assertRaises(ValueError):
                adaptive.admit_proposal(request,bad,catalog,catalog.values(),[],['generic'],prior=payload)

    def test_review_cannot_collapse_two_prior_spans(self):
        request='Inspect source and verify evidence'
        prior=plan_payload([objective('g1','Inspect source'),objective('g2','verify evidence')])
        reviewed=plan_payload([objective('g3',request)])
        with self.assertRaises(ValueError):
            adaptive.proposal_parts(request,reviewed,prior)

    def test_compound_exact_json_is_preserved_and_validated(self):
        catalog={n:self.tool(n) for n in ('inspect','verify')}
        named=[{'server':'generic','name':n} for n in catalog]
        request='Use inspect for w, then invoke verify with exactly {"resource_id":"w"}.'
        pinned=adaptive.literal_arguments(request,catalog,named)
        self.assertEqual(pinned,{'verify':{'resource_id':'w'}})
        proposal=self.proposal()
        proposal['steps'][1]['arguments']={'resource_id':'incorrect'}
        actual=adaptive.validate(proposal,catalog,named,literal=pinned)
        self.assertEqual(actual['steps'][1]['arguments'],{'resource_id':'w'})
        for invalid in ('{"resource_id":null}', '{"resource_id":"w","resource_id":"x"}','{"resource_id":NaN}'):
            with self.assertRaises(ValueError):
                adaptive.literal_arguments('Invoke verify with exactly '+invalid,catalog,named)
        self.assertEqual(adaptive.literal_arguments('Use inspect.',catalog,named),{})

    def test_schema_labeled_literals_are_not_tool_specific(self):
        catalog={'inspect':self.tool('inspect')}
        named=[{'server':'generic','name':'inspect'}]
        for request in ('Call inspect for resource_id r123. Report it.',
                        'Call inspect for resource ID r123.',
                        'Use inspect for resource r123.',
                        'Call inspect for resource_id "customer ABC".'):
            pinned=adaptive.current_arguments(request,catalog,named)
            expected='customer ABC' if '"' in request else 'r123'
            self.assertEqual(pinned,{'inspect':{'resource_id':expected}})
            actual=adaptive.validate({'steps':[{'id':'g1','goal':'Read resource','alias':'inspect','arguments':{'resource_id':'wrong'},'depends_on':[]}]},catalog,named,literal=pinned)
            self.assertEqual(actual['steps'][0]['arguments'],{'resource_id':expected})
        for request in ('Call inspect for resource_id.',
                        'Call inspect for resource_id r123 and resource_id r456.',
                        'Call inspect for resource_id r123 additional unquoted text.'):
            self.assertEqual(adaptive.current_arguments(request,catalog,named),{})
        catalog['inspect'].tool.input_schema['properties']['optional']={'type':'string'}
        self.assertEqual(adaptive.current_arguments('Call inspect for resource_id r123.',catalog,named),{})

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


class AdaptiveReadSharingTests(unittest.TestCase):
    def step(self,identity,fp='fp',risk='read',deps=(),op=None):
        return {'id':identity,'goal':identity,'name':'inspect','server':'generic','risk':risk,
                'schema_digest':'schema','connector_revision':'connection','grant_revision':'grant',
                'fingerprint':fp,'arguments':{},'depends_on':list(deps),
                **({'operation_id':op} if op else {})}

    def receipt(self,op='op-first',fp='fp',risk='read',label='M1',data=None):
        return {'kind':'mcp','server_id':'generic','tool_name':'inspect','operation_id':op,
                'fingerprint':fp,'label':label,'risk':risk,
                'schema_digest':'schema','connector_revision':'connection','grant_revision':'grant',
                'status':'returned' if risk=='read' else 'provider_acknowledged',
                'result':{'structuredContent':data or {'value':'actual'}}}

    def test_duplicate_goals_share_single_exact_current_receipt_without_dispatch(self):
        first=self.step('inspect',op='op-first')
        duplicate=self.step('duplicate')
        report=self.step('report',deps=['duplicate'])
        plan={'state':'active','steps':[first,duplicate,report]}
        evidence={'tool_receipts':[self.receipt()]}
        adaptive.share_verified_reads(plan,evidence)
        self.assertTrue(adaptive.summary(plan,evidence)['complete'])
        self.assertEqual({s['operation_id'] for s in plan['steps']},{'op-first'})
        self.assertEqual(adaptive.summary(plan,evidence)['steps'][1]['shared_receipt_from'],'inspect')
        self.assertEqual(len(evidence['tool_receipts']),1)
        self.assertIsNone(adaptive.next_step(plan,evidence))

    def test_wrong_fingerprint_or_mutation_does_not_share(self):
        first=self.step('inspect',op='op-first')
        wrong=self.step('different-resource',fp='other')
        mutate=self.step('write',risk='approval_required',fp='write',op='op-write')
        after=self.step('reinspect',deps=['write'])
        plan={'state':'active','steps':[first,wrong,mutate,after]}
        evidence={'tool_receipts':[self.receipt(),self.receipt('op-write','write','approval_required','M2')]}
        adaptive.share_verified_reads(plan,evidence)
        self.assertEqual(adaptive.statuses(plan,evidence)['different-resource']['state'],'pending')
        self.assertEqual(adaptive.statuses(plan,evidence)['reinspect']['state'],'pending')
        self.assertTrue(adaptive.fresh_read_required(after,plan,evidence))
        self.assertIsNone(after.get('operation_id'))

    def test_no_sharing_an_active_failed_or_unknown_job_or_a_mutation(self):
        first=self.step('inspect',op='op-first')
        repeat=self.step('repeat')
        for state in ('queued','failed'):
            plan={'state':'active','steps':[first.copy(),repeat.copy()]}
            evidence={'tool_receipts':[self.receipt(data={'id':'j','kind':'scan','state':state})]}
            adaptive.share_verified_reads(plan,evidence)
            self.assertIsNone(plan['steps'][1].get('operation_id'))
        first=self.step('write',risk='approval_required',op='op-first')
        repeat=self.step('repeat-write',risk='approval_required')
        plan={'state':'active','steps':[first,repeat]}
        adaptive.share_verified_reads(plan,{'tool_receipts':[self.receipt(risk='approval_required')]})
        self.assertIsNone(repeat.get('operation_id'))

    def monitored_plan(self):
        """The final observation is independently requested in the plan."""
        start={**self.step('submit',fp='submit',op='op-submit'),'goal':'Submit'}
        poll={**self.step('observe',fp=operations.call_fingerprint('generic','observe',{'job_id':'j'}),deps=['submit']),
              'name':'observe','arguments':{'job_id':'j'},'alias':'observe','goal':'Return terminal result'}
        started=self.receipt('op-submit','submit',label='M1',data={'id':'j','kind':'verify','state':'queued'})
        monitored={**self.receipt('monitor-final',poll['fingerprint'],label='M2',
                   data={'id':'j','kind':'verify','state':'succeeded'}),'tool_name':'observe','monitor_job_id':'j'}
        plan={'state':'active','steps':[start,poll],'coverage_required':True,
              'objective_coverage':{'submit':{'goal':'Submit'},'observe':{'goal':'Return terminal result'}}}
        return plan,started,monitored

    def test_unplanned_monitor_receipt_covers_exact_terminal_goal(self):
        plan,started,monitored=self.monitored_plan()
        evidence={'tool_receipts':[started,monitored]}
        self.assertEqual(adaptive.statuses(plan,evidence)['submit']['label'],'M2')
        self.assertEqual(adaptive.share_verified_reads(plan,evidence),1)
        result=adaptive.summary(plan,evidence)
        self.assertTrue(result['complete'])
        self.assertEqual(result['coverage_missing'],[])
        self.assertEqual(result['steps'][1]['label'],'M2')
        self.assertEqual(plan['steps'][1]['operation_id'],'monitor-final')
        self.assertEqual(result['steps'][1]['shared_receipt_from'],'monitor-final')
        self.assertEqual(adaptive.share_verified_reads(plan,evidence),0)
        self.assertEqual(len(evidence['tool_receipts']),2)

    def test_unplanned_monitor_receipt_rejects_wrong_binding_and_invalid_job(self):
        for updates in ({'server_id':'other'},{'tool_name':'other'},{'fingerprint':'other'},
                        {'schema_digest':'changed'},{'connector_revision':'changed'},{'grant_revision':'changed'},
                        {'status':'reused'},{'status':'error'},{'risk':'approval_required'},
                        {'operation_id':None},{'label':None},
                        {'result':{'structuredContent':{'id':'other','kind':'verify','state':'succeeded'}}},
                        {'result':{'structuredContent':{'value':'not a job'}}},
                        {'result':{'structuredContent':{'id':'j','kind':'verify','state':'running'}}},
                        {'result':{'structuredContent':{'id':'j','kind':'verify','state':'failed'}}}):
            with self.subTest(updates=updates):
                plan,started,monitored=self.monitored_plan()
                evidence={'tool_receipts':[started,{**monitored,**updates}]}
                self.assertEqual(adaptive.share_verified_reads(plan,evidence),0)
                self.assertFalse(adaptive.summary(plan,evidence)['complete'])

    def test_monitor_reuse_honors_live_scope_and_later_prerequisite(self):
        plan,started,monitored=self.monitored_plan()
        evidence={'tool_receipts':[started,monitored]}
        self.assertEqual(adaptive.share_verified_reads(plan,evidence,tools=[]),0)
        changed=SimpleNamespace(tool=SimpleNamespace(server_id='generic',name='observe',schema_digest='schema'),
            connection_revision='connection',grant=SimpleNamespace(risk='read',revision='rotated'))
        self.assertEqual(adaptive.share_verified_reads(plan,evidence,tools=[changed]),0)
        dependency=self.step('later',fp='later',op='op-later')
        plan['steps'].insert(1,dependency);plan['steps'][-1]['depends_on'].append('later')
        evidence['tool_receipts'].append(self.receipt('op-later','later',label='M3'))
        self.assertEqual(adaptive.share_verified_reads(plan,evidence),0)
        self.assertTrue(adaptive.fresh_read_required(plan['steps'][-1],plan,evidence))

    def test_existing_cache_hit_reconciles_only_its_actual_origin(self):
        plan,started,monitored=self.monitored_plan()
        target=plan['steps'][1];target['operation_id']='planned-poll'
        reused={**monitored,'kind':'mcp_reused','operation_id':'planned-poll','status':'reused',
                'source_operation_id':'monitor-final'}
        evidence={'tool_receipts':[started,monitored,reused]}
        self.assertEqual(adaptive.statuses(plan,evidence)['observe']['state'],'failed')
        reused['source_operation_id']='wrong-origin'
        self.assertEqual(adaptive.share_verified_reads(plan,evidence),0)
        reused['source_operation_id']='monitor-final'
        self.assertEqual(adaptive.share_verified_reads(plan,evidence),1)
        self.assertTrue(adaptive.summary(plan,evidence)['complete'])
        self.assertEqual(len(evidence['tool_receipts']),3)

    def test_latest_failed_read_cannot_be_replaced_by_older_success(self):
        plan,started,monitored=self.monitored_plan()
        failure={**monitored,'operation_id':'failed-refresh','status':'unacknowledged','label':None}
        evidence={'tool_receipts':[started,monitored,failure]}
        self.assertEqual(adaptive.share_verified_reads(plan,evidence),0)
        self.assertFalse(adaptive.summary(plan,evidence)['complete'])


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

class IndependentCoverageTests(unittest.TestCase):
    def test_review_recovers_missing_earlier_goal_and_preserves_source_order(self):
        request='Inspect the resource and check its current build. Do not deploy.'
        prior=plan_payload([objective('g1','check its current build','Check current build')])
        reviewed=plan_payload([*prior['objectives'],objective('g2','Inspect the resource')])
        rows,ledger,_=adaptive.proposal_parts(request,reviewed,prior)
        self.assertEqual([s['goal'] for s in rows['steps']],['Inspect the resource','Check current build'])
        self.assertEqual(ledger['g1']['source'],'check its current build')

    def test_review_rejects_unanchored_omitted_or_duplicate_goals(self):
        request='Read the record and examine its history.'
        initial=plan_payload([objective('g1','Read the record'),objective('g2','examine its history')])
        for rows in ([],initial['objectives'][:1],
            [objective('g1','invented action'),initial['objectives'][1]],
            [initial['objectives'][0],objective('g2','Read the record')],
            [initial['objectives'][0],objective('g1','examine its history')]):
            with self.assertRaises(ValueError):
                adaptive.proposal_parts(request,plan_payload(rows),initial)

    def test_missing_audited_goal_cannot_be_complete_even_with_real_receipt(self):
        step={'id':'g1','goal':'Read record','name':'record','server':'fixture',
              'fingerprint':'fp','operation_id':'op','depends_on':[]}
        ledger={'g1':{'goal':'Read record','source':'Read record'},
                'g2':{'goal':'Inspect history','source':'Inspect history'}}
        plan={'state':'active','steps':[step],'coverage_required':True,'objective_coverage':ledger}
        evidence={'tool_receipts':[{'kind':'mcp','status':'returned','server_id':'fixture',
            'tool_name':'record','fingerprint':'fp','operation_id':'op','label':'M1','result':{'structuredContent':{'value':'actual'}}}]}
        result=adaptive.summary(plan,evidence)
        self.assertEqual(result['steps'][0]['state'],'complete')
        self.assertEqual(result['coverage_missing'],['Inspect history'])
        self.assertFalse(result['complete'])


class AnswerIntentTests(unittest.TestCase):
    def test_review_reclassifies_answer_without_losing_executable_goals(self):
        request='Fetch the records, explain their differences and cite sources.'
        prior=plan_payload([objective('g1','Fetch the records'),objective('g2','explain their differences'),
                            objective('g3','cite sources')])
        corrected=plan_payload([prior['objectives'][0]],answers=['explain their differences','cite sources'])
        rows,ledger,answer=adaptive.proposal_parts(request,corrected,prior)
        self.assertEqual([r['id'] for r in rows['steps']],['g1'])
        self.assertEqual(set(ledger),{'g1'})
        self.assertEqual(answer,['explain their differences','cite sources'])

    def test_review_cannot_silently_discard_or_double_classify_goal(self):
        request='Fetch the records and explain the findings.'
        prior=plan_payload([objective('g1','Fetch the records'),objective('g2','explain the findings')])
        for answers in ([],['made up source'],['Fetch the records'],['explain the findings','Fetch the records']):
            with self.assertRaises(ValueError):
                adaptive.proposal_parts(request,plan_payload(prior['objectives'][:1],answers),prior)

    def test_synthesis_policy_is_connector_independent_and_preserves_receipts(self):
        self.assertTrue(adaptive.requires_synthesis({'steps':[{'risk':'read'}]}, {}))
        self.assertFalse(adaptive.requires_synthesis({'steps':[{'risk':'approval_required'}]}, {}))
        self.assertTrue(adaptive.requires_synthesis({'steps':[{'risk':'approval_required'}],
            'answer_requirements':['explain the findings']}, {}))

    def test_receipt_only_mutation_includes_actual_non_job_acknowledgment(self):
        step={'id':'g1','goal':'Create record','name':'create','server':'generic',
              'risk':'approval_required','operation_id':'op','fingerprint':'fp','depends_on':[]}
        plan={'state':'complete','steps':[step]}
        result={'kind':'mcp','status':'provider_acknowledged','server_id':'generic',
                'tool_name':'create','operation_id':'op','fingerprint':'fp',
                'label':'M1','result':{'structuredContent':{'receipt':'actual-write-token'}}}
        unrelated={**result,'operation_id':'other','label':'M2','result':{'structuredContent':{'receipt':'unrelated-token'}}}
        evidence={'tool_receipts':[result,unrelated]}
        report=adaptive.report(plan,evidence)
        self.assertIn('actual-write-token',report)
        self.assertIn('Provider acknowledged create [M1]',report)
        self.assertNotIn('unrelated-token',report)
        self.assertFalse(adaptive.requires_synthesis(plan,evidence))

class UnifiedIntentTests(unittest.TestCase):
    def test_noop_audit_has_no_operation_or_literal_binding(self):
        prompt='Do not call publish_changes for workspace_id w123. Explain what the tool does.'
        rows,ledger,answer=adaptive.proposal_parts(prompt,plan_payload(answers=['Explain what the tool does']))
        self.assertEqual((rows,ledger),({'steps':[]},{}))
        self.assertEqual(adaptive.named_objectives(ledger,[]),{})
        self.assertEqual(answer,['Explain what the tool does'])

    def test_release_noun_does_not_create_a_write_obligation(self):
        prompt='Use Exa MCP to find the latest stable Python release and explain changes.'
        hints=operations.catalog_mentions(prompt,[],connector_names={'Exa':['exa']})
        self.assertEqual(hints['servers'],['exa'])
        self.assertNotIn('allows_action',hints)
        self.assertNotIn('required',hints)
        plan={'state':'complete','steps':[{'id':'g1','goal':'Find stable Python release',
            'name':'search','server':'exa','risk':'read','fingerprint':'fp','operation_id':'op','depends_on':[]}],
            'answer_requirements':['explain changes']}
        evidence={'tool_receipts':[{'kind':'mcp','status':'returned','server_id':'exa','tool_name':'search',
            'fingerprint':'fp','operation_id':'op','label':'M1','result':{'structuredContent':{'version':'3.x'}}}]}
        self.assertTrue(adaptive.summary(plan,evidence)['complete'])
        self.assertTrue(adaptive.requires_synthesis(plan,evidence))

    def test_audited_scope_restricts_without_keyword_permission(self):
        policy=adaptive.audited_scope({'scope':{'servers':['a'],'read_only':True,'wait_for_jobs':False}},['a','b'])
        self.assertEqual(policy,{'servers':['a'],'read_only':True,'wait_for_jobs':False})
        with self.assertRaises(ValueError):
            adaptive.audited_scope({'scope':{'servers':['b'],'read_only':False,'wait_for_jobs':True}},['a','b'],policy)
        self.assertEqual(adaptive.audited_scope({},['a','b'],policy),policy)

    @unittest.skipIf(schema_validator is None,"Requires the reviewed schema SDK")
    def test_repeated_named_tool_uses_each_audited_clause_exactly(self):
        first=AdaptivePlanTests().tool('inspect_resource')
        catalog={'inspect_resource':first}
        coverage={'g1':{'goal':'first','source':'Call inspect_resource for resource_id r123'},
                  'g2':{'goal':'second','source':'Call inspect_resource for resource_id r456'}}
        named=adaptive.named_objectives(coverage,[first])
        literal=adaptive.objective_arguments(coverage,catalog,named)
        self.assertEqual(literal,{'g1':{'inspect_resource':{'resource_id':'r123'}},
                                  'g2':{'inspect_resource':{'resource_id':'r456'}}})
        rows={'steps':[{'id':i,'goal':row['goal'],'alias':'inspect_resource','arguments':{'resource_id':'bad'},'depends_on':[]}
                       for i,row in coverage.items()]}
        plan=adaptive.validate(rows,catalog,goals={'g1':'first','g2':'second'},literal=literal,named_by_goal=named)
        self.assertEqual([s['arguments']['resource_id'] for s in plan['steps']],['r123','r456'])
        self.assertNotEqual(plan['steps'][0]['fingerprint'],plan['steps'][1]['fingerprint'])

    @unittest.skipIf(schema_validator is None,"Requires reviewed schema SDK")
    def test_read_only_effect_can_request_exact_approval_tool_without_broadening_scope(self):
        g=AdaptivePlanTests().tool('execute_command','approval_required')
        scope={'read_only':True,'servers':['generic']}
        names={'g1':[{'server':'generic','name':'execute_command','risk':'approval_required'}]}
        self.assertEqual(adaptive.scoped_tools(scope,[g]),())
        self.assertEqual(adaptive.scoped_tools(scope,[g],named_by_goal=names),(g,))
        row={'id':'g1','goal':'Read current directory','alias':'execute_command',
             'arguments':{'resource_id':'r123'},'depends_on':[]}
        catalog={'execute_command':g}
        accepted=adaptive.validate({'steps':[row]},catalog,named_by_goal=names,scope=scope)
        self.assertEqual(accepted['steps'][0]['risk'],'approval_required')
        with self.assertRaises(ValueError):
            adaptive.validate({'steps':[{**row,'id':'g2'}]},catalog,named_by_goal=names,scope=scope)


class CanonicalOutcomeTests(unittest.TestCase):
    def test_denial_is_a_backend_terminal_outcome_not_success(self):
        step={'id':'g1','goal':'Publish','server':'s','name':'publish','operation_id':'op',
              'fingerprint':'fp','risk':'approval_required','depends_on':[]}
        plan={'state':'active','steps':[step]}
        pending={'operation_waiting':{'operation_id':'op','fingerprint':'fp','server_id':'s',
                  'tool_name':'publish','operation_state':'awaiting_approval'}}
        self.assertEqual(adaptive.statuses(plan,pending)['g1']['operation_state'],'awaiting_approval')
        self.assertFalse(adaptive.summary(plan,pending)['complete'])
        denied={'external_attempts':[{'operation_id':'op','fingerprint':'fp','server_id':'s',
                'tool_name':'publish','operation_state':'denied','status':'blocked','reason':'User rejected this operation'}]}
        self.assertEqual(adaptive.statuses(plan,denied)['g1']['state'],'denied')
        self.assertIsNone(adaptive.next_step(plan,denied))
        self.assertEqual(operations.objective_outcome(step,denied),'denied')
        self.assertFalse(adaptive.summary(plan,denied)['complete'])
        self.assertIn('User rejected',adaptive.report(plan,denied))
        denied['external_attempts'][0]['operation_id']='unrelated'
        self.assertNotEqual(adaptive.statuses(plan,denied)['g1']['state'],'denied')

    @unittest.skipIf(schema_validator is None,"Requires reviewed schema SDK")
    def test_reference_resolves_only_verified_dependency(self):
        catalog={n:AdaptivePlanTests().tool(n) for n in ('inspect','verify')}
        rows={'steps':[
            {'id':'a','goal':'Inspect','alias':'inspect','arguments':{'resource_id':'w'},'depends_on':[]},
            {'id':'b','goal':'Verify','alias':'verify','arguments':{'resource_id':{'$objective':'a','path':['id']}},'depends_on':['a']}]}
        plan=adaptive.validate(rows,catalog)
        a,b=plan['steps'];a['operation_id']='op'
        self.assertIsNone(adaptive.resolve_arguments(b,plan,{}))
        receipt={'kind':'mcp','status':'returned','server_id':'generic','tool_name':'inspect',
            'operation_id':'op','fingerprint':a['fingerprint'],'label':'M1','result':{'structuredContent':{'id':'verified'}}}
        self.assertEqual(adaptive.resolve_arguments(b,plan,{'tool_receipts':[receipt]}),{'resource_id':'verified'})
        self.assertIsNone(adaptive.resolve_arguments(b,plan,{'tool_receipts':[{**receipt,'operation_id':'other'}]}))
        rows['steps'][1]['depends_on']=[]
        with self.assertRaises(ValueError):adaptive.validate(rows,catalog)


class ProgressiveReconciliationTests(unittest.TestCase):
    def test_delta_preserves_accepted_objectives_and_holds_effect_for_missing_read(self):
        request='Inspect the resource, then update it.'
        effect={'id':'write','goal':'Update','alias':'write','arguments':{'value':1},'risk':'approval_required',
                'depends_on':[],'operation_id':None}
        plan={'steps':[effect],'scope':{'servers':[],'read_only':False,'wait_for_jobs':True},
              'objective_coverage':{'write':{'source':'update it','goal':'Update'}},'answer_requirements':[]}
        read={'id':'read','goal':'Inspect','alias':'read','arguments':{},'risk':'read','depends_on':[]}
        delta={'steps':[read],'scope':plan['scope'],
               'objective_coverage':{'read':{'source':'Inspect the resource','goal':'Inspect'}},'answer_requirements':[]}
        self.assertTrue(adaptive.append_additions(plan,delta,'a'*64,request,effect))
        added=plan['steps'][1]
        self.assertEqual(effect['arguments'],{'value':1})
        self.assertEqual(effect['depends_on'],[added['id']])
        self.assertEqual(adaptive.next_step(plan,{}),added)
        self.assertEqual(plan['objective_coverage']['write']['source'],'update it')
        self.assertEqual(len(plan['objective_coverage']),2)

    def test_reconciliation_is_keyed_to_receipts_not_model_wording(self):
        plan={'steps':[]}
        a=adaptive.reconciliation_basis(plan,{},'completion')
        self.assertEqual(a,adaptive.reconciliation_basis({**plan,'reason':'different model wording'}, {},'completion'))
        self.assertNotEqual(a,adaptive.reconciliation_basis(plan,{'tool_receipts':[{
            'server_id':'fixture','tool_name':'read','fingerprint':'fp','status':'returned',
            'result':{'structuredContent':{'value':1}}}]},'completion'))

    def test_prerequisite_after_effect_phrase_is_still_before_approval(self):
        request='Update the resource, but first inspect it.'
        effect={'id':'write','goal':'Update','alias':'write','arguments':{},'risk':'approval_required','depends_on':[]}
        scope={'servers':[],'read_only':False,'wait_for_jobs':True}
        plan={'steps':[effect],'scope':scope,'objective_coverage':{'write':{'source':'Update the resource','goal':'Update'}},'answer_requirements':[]}
        read={'id':'read','goal':'Inspect','alias':'read','arguments':{},'risk':'read','depends_on':[]}
        extension={'steps':[read],'scope':scope,'objective_coverage':{'read':{'source':'first inspect it','goal':'Inspect'}},'answer_requirements':[]}
        self.assertTrue(adaptive.append_additions(plan,extension,'b'*64,request,effect))
        self.assertEqual(adaptive.next_step(plan,{}),plan['steps'][1])

    def test_new_goal_id_cannot_replay_attempted_effect(self):
        step={'id':'reconcile-new','risk':'approval_required','fingerprint':'same'}
        plan={'attempts':[{'goal':'original','fingerprint':'same','operation_id':'original-op'}]}
        self.assertFalse(adaptive.eligible_attempt(step,plan,{}))
        self.assertTrue(adaptive.eligible_attempt({**step,'fingerprint':'different'},plan,{}))
