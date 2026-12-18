"""Public selection/evidence contracts for the generic Auto runtime."""
import unittest
from types import SimpleNamespace
import tool_routing

def request(text, mode='auto'):
    return SimpleNamespace(content=text, tool_mode=mode, python=False, web_search=False, github=False)

class RuntimeDiscoveryTests(unittest.TestCase):
    def test_auto_offer_does_not_depend_on_topic(self):
        for prompt in ('Hello','What is the weather today?','What happened to the build?'):
            req=request(prompt)
            route=tool_routing.route(req,['web','python','github'])
            self.assertEqual(set(tool_routing.semantic_candidates(req,['web','python','github'],route)),
                             {'search_web','run_python','github_read'})
            self.assertFalse(route['web_search']) # selection is not dispatch

if __name__=='__main__': unittest.main()

class RuntimeSchemaTests(unittest.TestCase):
    def test_auto_catalog_exposes_authorized_web_and_custom_plugin(self):
        import research_chat
        plugin={'id':'inventory','key':'inventory@1.0.0','digest':'abcdefgh123','description':'Look up inventory',
                'parameters':{'type':'object','properties':{},'additionalProperties':False}}
        req=request('Find the latest inventory')
        enabled=['web',plugin['key']]
        routing=tool_routing.route(req,enabled)
        routing['semantic_candidates']=tool_routing.semantic_candidates(req,enabled,routing,[plugin])
        plan={'enabled':enabled,'plugins':[plugin],'routing':routing}
        self.assertEqual({x['function']['name'] for x in research_chat.tool_schemas(req,plan)},
                         {'search_web','plugin_inventory_abcdefgh'})
        self.assertEqual(research_chat.tool_schemas(req,{**plan,'enabled':[]}),[])

class ReceiptTests(unittest.TestCase):
    def test_current_verified_sources_are_not_transferred_as_permission(self):
        from source_contract import labels, record, valid
        evidence={'sources':[{'label':'A1','text':'success'},{'label':'F1','text':'file'},{'label':'B1','text':'failed'}]}
        record(evidence,'new_connector',['A1'])
        record(evidence,'another_connector',['B1'],'failed')
        self.assertEqual(labels(evidence),('A1',))
        self.assertTrue(valid('Result [A1, F1]',labels(evidence),evidence))
        self.assertFalse(valid('Result [Z9]',labels(evidence),evidence))
        self.assertFalse(valid('No access.',labels(evidence),evidence))
