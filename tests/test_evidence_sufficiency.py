"""Coverage at the solver's actual source-section and execution seams."""
import unittest

import answer_grounding as g
from engine_v2 import sufficiency, progress


def web(label, text, url='https://example.org/docs'):
    return {'kind':'web','label':label,'name':'official','url':url,'text':text}


def item(requirement, status, text='', sources=(), gap=''):
    return {'requirement':requirement,'status':status,'text':text,
            'sources':list(sources),'gap':gap}


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.rows=[web('W1','Aster 2.9.0 is the latest stable release.')]
        self.packet=g.evidence_packet(self.rows)

    def test_supported_but_incomplete_does_not_finalize(self):
        payload={'requirements':[
            item('Current release','supported','Aster 2.9.0 is the latest stable release.',['W1']),
            item('Major improvements','missing',gap='Find substantive improvements in official release notes.')]}
        result=g.checked_coverage_review(payload,self.packet)
        self.assertEqual(result['coverage'][0]['status'],'supported')
        self.assertEqual(result['coverage'][1]['status'],'missing')
        self.assertFalse(result['complete'])
        self.assertIn('Major improvements',result['answer'])
        self.assertTrue(g.verify_section_receipt(result['answer'],result,self.rows))
        self.assertNotIn('Find substantive improvements in official release notes.',result['answer'])

    def test_invalid_supported_section_is_a_gap_not_a_success(self):
        result=g.checked_coverage_review({'requirements':[
            item('Release','supported','Aster 8.9.1 is the latest stable release.',['W1']),
            item('Notes','supported','Feature detail',['W999'])]},self.packet)
        self.assertFalse(result['complete'])
        self.assertEqual(result['sections'],[])
        self.assertTrue(all(row['status']=='missing' for row in result['coverage']))

    def test_prior_requirement_cannot_disappear(self):
        result=g.checked_coverage_review({'requirements':[
            item('Release','supported','Aster 2.9.0 is the latest stable release.',['W1'])]},
            self.packet,prior=['Release','Major improvements'])
        self.assertFalse(result['complete'])
        self.assertEqual(result['coverage'][-1]['requirement'],'Major improvements')
        self.assertTrue(g.verify_section_receipt(result['answer'],result,self.rows))

    def test_no_arbitrary_requirement_ceiling(self):
        rows=[web('W1','Actual result')]
        packet=g.evidence_packet(rows)
        result=g.checked_coverage_review({'requirements':[
            item('Requested detail '+str(n),'supported','Actual result',['W1']) for n in range(64)]},packet)
        self.assertTrue(result['complete'])
        self.assertEqual(len(result['sections']),64)
        self.assertNotIn('maxItems',g.coverage_schema(packet)['properties']['requirements'])
        self.assertTrue(g.verify_section_receipt(result['answer'],result,rows))

    def test_receipt_rejects_injected_gap_link_and_duplicate_coverage(self):
        result=g.checked_coverage_review({'requirements':[
            item('Release','supported','Aster 2.9.0 is the latest stable release.',['W1']),
            item('Detail [click](https://invented.example/)','missing',gap='not returned')]},self.packet)
        self.assertNotIn('invented.example',result['answer'])
        self.assertTrue(g.verify_section_receipt(result['answer'],result,self.rows))
        self.assertFalse(g.verify_section_receipt(result['answer']+' forged',result,self.rows))
        with self.assertRaises(ValueError):
            g.checked_coverage_review({'requirements':[item('Release','missing'),
                item(' release ','missing')]},self.packet)

    def test_partial_checked_text_retained_with_gap(self):
        rows=self.rows+[web('W2','Parallel indexing improves throughput.')]
        result=g.checked_coverage_review({'requirements':[
            item('Improvements','partial','Parallel indexing improves throughput.',['W2'],
                 'Find another documented improvement')]},g.evidence_packet(rows))
        self.assertFalse(result['complete'])
        self.assertIn('Parallel indexing',result['answer'])
        self.assertTrue(g.verify_section_receipt(result['answer'],result,rows))

    def test_failed_refinement_preserves_only_prior_verified_packet(self):
        result=g.checked_coverage_review({'requirements':[
            item('Release','supported','Aster 2.9.0 is the latest stable release.',['W1']),
            item('Details','missing',gap='Find details')]},self.packet)
        review={**result,'status':'partial_source_sections'}
        new=self.rows+[web('W2','New but unreconciled evidence')]
        text,retained=g.retain_prior_coverage(result['answer'],review,new)
        self.assertIn('2.9.0',text)
        self.assertIn('earlier checked evidence',text)
        self.assertNotIn('New but unreconciled evidence',text)
        self.assertEqual(retained['unreconciled_sources'],['W2'])
        self.assertTrue(g.verify_section_receipt(text,retained,new))
        self.assertFalse(g.verify_section_receipt(text,{**retained,'unreconciled_sources':[]},new))
        self.assertIsNone(g.retain_prior_coverage(result['answer'],review,[web('W1','Tampered source'),new[1]]))

    def test_review_context_accounts_for_coverage_schema_and_prior(self):
        messages,packet=g.review_request('Find release and notes','untrusted draft',self.rows,{},16000,
            return_packet=True,sectioned=True,coverage=['Release','Notes'])
        import json
        self.assertEqual(json.loads(messages[-1]['content'])['prior_requirements'],['Release','Notes'])
        self.assertNotIn('untrusted draft',messages[-1]['content'])
        self.assertIn('coverage',messages[0]['content'].lower())
        self.assertIsNone(g.review_request('Question','',self.rows,{},40,
            return_packet=True,sectioned=True,coverage=['Release']))

    def test_novel_evidence_not_renamed_labels_or_attempt_counts(self):
        a={'sources':self.rows,'python':[]}
        b={'sources':self.rows+[dict(self.rows[0],label='W9')],'python':[]}
        c={'sources':b['sources']+[web('W2','New official feature')],'python':[]}
        self.assertEqual(sufficiency.basis(a),sufficiency.basis(b))
        self.assertNotEqual(sufficiency.basis(a),sufficiency.basis(c))
        state={'generation':5,'messages':[],'evidence':a}
        state['execution_observations']=progress.observe(state)['execution_observations']
        self.assertTrue(progress.observe(state)['stop'])
        state['assessment']={'basis':sufficiency.basis(a),'continue':True}
        next_state=progress.observe(state)
        self.assertFalse(next_state['stop'])
        state['execution_observations']=next_state['execution_observations']
        self.assertTrue(progress.observe(state)['stop'])

    def test_policy_does_not_restart_same_evidence_or_after_resource_stop(self):
        current={'basis':'same','complete':False,'coverage':[{'status':'missing','requirement':'notes','gap':'notes'}]}
        self.assertTrue(sufficiency.should_continue(current,prior=None,execution_stopped=False,read_available=True))
        self.assertFalse(sufficiency.should_continue(current,prior=current,execution_stopped=False,read_available=True))
        self.assertFalse(sufficiency.should_continue(current,prior=None,execution_stopped=True,read_available=True))
        self.assertFalse(sufficiency.should_continue(current,prior=None,execution_stopped=False,read_available=False))
        self.assertFalse(sufficiency.should_continue(dict(current,complete=True),prior=None,execution_stopped=False,read_available=True))
        self.assertFalse(sufficiency.should_continue(dict(current,invalid_requirements=['notes']),prior=None,execution_stopped=False,read_available=True))


if __name__=='__main__':
    unittest.main()
