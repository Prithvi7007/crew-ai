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
