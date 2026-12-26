import unittest
from response_contract import finalize_greeting


class GreetingBoundary(unittest.TestCase):
    def test_only_bare_greeting_and_no_tool_evidence(self):
        raw='The user said Hi. I should respond warmly. Hello!'
        for q,evidence in [('Hi, explain this code',{}),('Hi',{'sources':[{'kind':'file'}]}),('Return only the exact text',{})]:
            self.assertEqual(finalize_greeting(q,raw,evidence),raw)
        e={}
        self.assertEqual(finalize_greeting('Hi!',raw,e),'Hi! How can I help you today?')
        self.assertEqual(e['greeting_output']['status'],'boundary_fallback')
        self.assertNotIn(raw,str(e))
    def test_model_reply_preserved(self):
        e={}
        self.assertEqual(finalize_greeting('Hello','Hello! How can I help?',e),'Hello! How can I help?')
        self.assertEqual(e['greeting_output']['status'],'model_reply_accepted')
