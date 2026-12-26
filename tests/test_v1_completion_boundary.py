"""Explicit user constraints, not provider/model text, bind proposed arguments."""
import unittest
from engine_v2 import operations


class CompletionBoundaryTests(unittest.TestCase):
    def test_mismatching_schema_valid_exact_arguments_cannot_reach_approval(self):
        request='Read the record first. Use update_record with exactly {"value":"target","count":2} after the read. Wait for approval.'
        matching={'count':2,'value':'target'}
        mismatch={'count':2,'value':'another'}
        self.assertIsNone(operations.proposal_argument_error(request,('update_record','mcp_records_update_record'),matching))
        self.assertIsNotNone(operations.proposal_argument_error(request,('update_record','mcp_records_update_record'),mismatch))

    def test_exact_comparison_preserves_json_types_and_rejects_conflicting_constraints(self):
        tool=('set_value',)
        self.assertIsNotNone(operations.proposal_argument_error('Call set_value with exactly {"enabled":true}',tool,{'enabled':1}))
        self.assertIsNotNone(operations.proposal_argument_error('Call set_value with exactly {"value":1,"value":2}',tool,{'value':2}))
        request='Call set_value with exactly {"value":1}; then call set_value with exactly {"value":2}.'
        self.assertIsNotNone(operations.proposal_argument_error(request,tool,{'value':1}))

    def test_argument_contract_does_not_infer_intent_or_other_tool_arguments(self):
        self.assertIsNone(operations.proposal_argument_error('Call report with exactly {"format":"csv"}',('get_status',),{'job_id':'receipt-1'}))
        self.assertIsNone(operations.proposal_argument_error('Start the job and use its returned identifier.',('get_status',),{'job_id':'receipt-1'}))
        self.assertIsNone(operations.proposal_argument_error('Explain this payload: {"value":"x"}',('set_value',),{'value':'y'}))

    def test_explicit_plain_integer_preserves_value_without_decoration(self):
        import response_contract
        evidence={'sources':[]}
        result=response_contract.finalize_plain_output('Compute 12 + 9. Respond with only the integer, no punctuation.','**21**',evidence)
        self.assertEqual(result,'21')
        self.assertEqual(evidence['plain_output']['status'],'format_normalized')
        self.assertEqual(response_contract.finalize_plain_output('Explain the calculation.','**21**',{}),'**21**')
        self.assertEqual(response_contract.finalize_plain_output('Return only the integer.','**21** or 22',{}),'**21** or 22')

    def test_artifact_status_comes_from_verified_manifest_not_provider_prose(self):
        import response_contract
        artifacts=[
            {'artifact_id':'a'*64,'filename':'report.csv','lifecycle':'ready','byte_size':17,'sha256':'b'*64},
            {'artifact_id':'c'*64,'filename':'missing.pdf','lifecycle':'unavailable','byte_size':None,'sha256':None},
            {'artifact_id':'d'*64,'filename':'unverified.xlsx','lifecycle':'ready','byte_size':0,'sha256':None},
        ]
        text,receipt=response_contract.artifact_status_report(artifacts)
        self.assertIn('Downloadable: `report.csv`',text)
        self.assertIn('Unavailable: `missing.pdf`',text)
        self.assertNotIn('Downloadable: `unverified.xlsx`',text)
        self.assertIn('Unavailable: `unverified.xlsx`',text)
        self.assertTrue(response_contract.verify_artifact_status_report(text,receipt,artifacts))
        self.assertFalse(response_contract.verify_artifact_status_report(text+'\nDownloadable: invented.zip',receipt,artifacts))
        changed=[{**artifacts[0],'filename':'changed.csv'},*artifacts[1:]]
        self.assertFalse(response_contract.verify_artifact_status_report(text,receipt,changed))

    def test_checked_source_receipt_allows_only_exact_backend_artifact_report(self):
        import answer_grounding as grounding
        import response_contract
        sources=[{'kind':'mcp','label':'M1','name':'fixture','text':'The export job returned results.','url':''}]
        review=grounding.checked_useful_review(
            {'sections':[{'text':'The export job returned results.','sources':['M1']}],'next_read':''},
            grounding.evidence_packet(sources))
        manifest=[{'artifact_id':'a'*64,'filename':'report.csv','lifecycle':'ready','byte_size':17,'sha256':'b'*64}]
        report,receipt=response_contract.artifact_status_report(manifest)
        answer=review['answer']+'\n\n'+report
        review['artifact_status_receipt']=receipt
        self.assertTrue(grounding.verify_section_receipt(answer,review,sources))
        self.assertFalse(grounding.verify_section_receipt(answer+'\nDownloadable: invented.zip',review,sources))
        self.assertFalse(grounding.verify_section_receipt(answer.replace('report.csv','unknown.csv'),review,sources))

    def test_no_call_review_uses_relevant_current_reviewed_reads_not_all_available_tools(self):
        from types import SimpleNamespace
        from engine_v2 import completion
        def tool(alias,name,risk):
            return SimpleNamespace(tool=SimpleNamespace(alias=alias,name=name,description='fixture capability'),
                                   grant=SimpleNamespace(risk=risk))
        view=[tool('a','current_reserve_code','read'),tool('b','archive_dispatch_code','read'),
              tool('c','set_reserve_code','approval_required'),tool('d','private_reserve_code','read')]
        offered={a:{} for a in ('a','b','c')}
        text='Get the current reserve code and the archive dispatch code.'
        self.assertEqual(set(completion.relevant_reads(text,view,offered,{})),{'a','b'})
        self.assertEqual(completion.relevant_reads('Great, thanks!',view,offered,{}),[])
        self.assertEqual(completion.relevant_reads('Draft exactly: Reference: [code]. Use the earlier value.',view,offered,{}),[])
        result=completion.checked_requirements({'requirements':[{'alias':'a','source_span':'current reserve code'}]},text,['a','b'])
        self.assertEqual(result,[{'alias':'a','source_span':'current reserve code'}])
        for payload in (
            {'requirements':[{'alias':'c','source_span':'current reserve code'}]},
            {'requirements':[{'alias':'a','source_span':'not in the request'}]},
            {'requirements':[{'alias':'a','source_span':'current reserve code','arguments':{}}]},
        ):
            with self.assertRaises(ValueError):completion.checked_requirements(payload,text,['a','b'])
