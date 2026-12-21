"""Regression for Qwen4's citation failure and structured MCP route results."""
import json
import unittest
import answer_grounding as g

def route(label,origin,price):
    row={'origin':origin,'destination':'DEN','nonstop':{'lowest_fare_usd':price}}
    return {'kind':'mcp','label':label,'name':'get_route','text':json.dumps({
        'content':[{'type':'text','text':json.dumps(row)}],
        'structuredContent':row,'isError':False})}

class Sections(unittest.TestCase):
    def setUp(self):
        self.rows=[route('M1','MCO',294.01),route('M2','TPA',356.00)]
        self.packet=g.evidence_packet(g.source_views(self.rows))

    def test_invalid_model_reference_does_not_destroy_other_section(self):
        result=g.checked_section_review({'sections':[
            {'text':'Orlando nonstop fare: $294.01','sources':['M1']},
            {'text':'Invented fare: $100','sources':['M999']},
            {'text':'Tampa nonstop fare: $356.00','sources':['M2']}]},self.packet)
        self.assertIn('Orlando nonstop fare: $294.01 [M1]',result['answer'])
        self.assertIn('Tampa nonstop fare: $356.00 [M2]',result['answer'])
        self.assertNotIn('Invented fare',result['answer'])
        self.assertEqual(result['omitted'],1)
        self.assertTrue(g.verify_section_receipt(result['answer'],result,self.rows))

    def test_schema_has_current_source_enum_and_deduplicated_structured_json(self):
        messages,packet=g.review_request('Compare two routes','',self.rows,{},16000,
                                         return_packet=True,sectioned=True)
        schema=g.section_schema(packet)
        self.assertEqual(schema['properties']['sections']['items']['properties']['sources']['items']['enum'],['M1','M2'])
        visible=json.loads(messages[-1]['content'])['sources']
        self.assertEqual(visible[0]['id'],'M1')
        self.assertEqual(json.loads(visible[0]['text'])['nonstop']['lowest_fare_usd'],294.01)

    def test_bad_version_link_and_inline_reference_are_omitted(self):
        packet=g.evidence_packet([{'label':'M1','kind':'mcp','name':'official','text':'Latest stable release Aster 2.9.0. https://example.org/official'}])
        result=g.checked_section_review({'sections':[
            {'text':'Aster 2.9.0 [M1] is latest.', 'sources':['M1']},
            {'text':'Aster 9.9.9 is latest.', 'sources':['M1']},
            {'text':'[bad](https://invented.example/)', 'sources':['M1']},
            {'text':'False [M2]', 'sources':['M1']}]},packet)
        self.assertIn('2.9.0',result['answer'])
        self.assertNotIn('9.9.9',result['answer'])
        self.assertNotIn('invented.example',result['answer'])
        self.assertNotIn('[M2]',result['answer'])
        self.assertEqual(result['omitted'],3)

    def test_no_source_does_not_fabricate_a_citation(self):
        result=g.checked_section_review({'sections':[{'text':'Invented claim','sources':['M999']}]},self.packet)
        self.assertEqual(result['answer'],'')
        self.assertEqual(result['omitted'],1)

    def test_backend_renders_exact_links_without_discarding_valid_prose(self):
        rows=[{'label':'M1','kind':'mcp','name':'official','text':json.dumps({
            'content':[{'type':'text','text':'Latest stable release Aster 2.9.0.\nURL: https://example.org/releases/2.9.0\nNew feature: parallel execution.'}],
            '_meta':{'url':'https://hidden.example/private'},'isError':False})},
            {'label':'M2','kind':'mcp','name':'other','text':'https://other.example/docs'}]
        packet=g.evidence_packet(g.source_views(rows))
        result=g.checked_section_review({'sections':[
            {'text':'The latest stable version is [2.9.0](https://invented.example/release). It adds parallel execution.\nSource: https://wrong.example/news',
             'sources':['M1']}]},packet)
        self.assertEqual(result['omitted'],0)
        self.assertIn('latest stable version is 2.9.0',result['answer'])
        self.assertIn('parallel execution',result['answer'])
        self.assertIn('](https://example.org/releases/2.9.0)',result['answer'])
        for url in ('invented.example','wrong.example','other.example','hidden.example'):
            self.assertNotIn(url,result['answer'])
        self.assertTrue(g.verify_section_receipt(result['answer'],result,rows))
        self.assertFalse(g.verify_section_receipt(result['answer'].replace('example.org','forged.example'),result,rows))

    def test_backend_strips_unsafe_model_links_but_checks_remaining_facts(self):
        rows=[{'label':'M1','kind':'mcp','name':'official','text':'Latest stable release Aster 2.9.0. https://example.org/official https://127.0.0.1/private https://alice:secret@example.org/private'}]
        packet=g.evidence_packet(g.source_views(rows))
        result=g.checked_section_review({'sections':[
            {'text':'Aster 2.9.0 is current. [Guide](https:/invented.example/path) [Help](javascript:alert(1))', 'sources':['M1']},
            {'text':'Aster 9.9.9 is latest. [Official](https://example.org/official)', 'sources':['M1']},
            {'text':'[Guide](https://invented.example)', 'sources':['M1']}]},packet)
        self.assertEqual(result['omitted'],2)
        self.assertIn('Aster 2.9.0 is current',result['answer'])
        self.assertNotIn('9.9.9',result['answer'])
        for value in ('invented.example','javascript:','127.0.0.1','alice:secret'):
            self.assertNotIn(value,result['answer'])
        self.assertTrue(g.verify_section_receipt(result['answer'],result,rows))

    def test_server_links_are_deduplicated_and_limited_to_retained_bounded_sources(self):
        rows=[{'label':'M1','kind':'web','name':'Official','url':'https://example.org/official',
               'text':'The release adds parallel execution.'},
              {'label':'M2','kind':'mcp','name':'Official','text':'Parallel execution. https://example.org/official https://example.org/extra'},
              {'label':'M3','kind':'mcp','name':'Unselected','text':'https://example.org/unselected'}]
        bounded=[rows[0],{**rows[1],'text':'Parallel execution. https://example.org/official'},rows[2]]
        packet=g.evidence_packet(bounded)
        result=g.checked_section_review({'sections':[
            {'text':'Parallel execution is supported.', 'sources':['M1','M2']},
            {'text':'Parallel execution improves throughput.', 'sources':['M2']}]},packet)
        self.assertEqual(result['omitted'],0)
        self.assertEqual(result['answer'].count('](https://example.org/official)'),1)
        self.assertNotIn('https://example.org/extra',result['answer'])
        self.assertNotIn('https://example.org/unselected',result['answer'])
        self.assertTrue(g.verify_section_receipt(result['answer'],result,rows))

    def test_server_does_not_invent_truncated_or_browser_normalized_private_links(self):
        rows=[{'kind':'web','label':'W1','name':'Official','url':'https://example.org/real.',
               'text':'Parallel execution support.'},
              {'kind':'mcp','label':'M1','name':'Docs','text':'Parallel execution support. '
               'https://example.org/path(foo) http://127.1/private http://0x7f.0.0.1/private'}]
        result=g.checked_section_review({'sections':[
            {'text':'Parallel execution is supported.', 'sources':['W1','M1']}]},
            g.evidence_packet(rows))
        self.assertEqual(result['omitted'],0)
        self.assertIn('](https://example.org/real.)',result['answer'])
        for url in ('https://example.org/path','http://127.1','http://0x7f.0.0.1'):
            self.assertNotIn(url,result['answer'])
        self.assertTrue(g.verify_section_receipt(result['answer'],result,rows))

    def test_more_than_prior_section_ceiling_retained_and_receipt_verified(self):
        payload={'sections':[{'text':f'Route detail {i}: Orlando nonstop fare $294.01',
                             'sources':['M1']} for i in range(40)]}
        result=g.checked_section_review(payload,self.packet)
        self.assertEqual(len(result['sections']),40)
        self.assertEqual(result['omitted'],0)
        self.assertNotIn('maxItems',g.section_schema(self.packet)['properties']['sections'])
        self.assertTrue(g.verify_section_receipt(result['answer'],result,self.rows))
