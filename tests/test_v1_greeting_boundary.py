"""Verify the provider boundary is not a prompt-specific reply generator."""
import json
import unittest
from betelgeuse_backend import events


class Response:
    def __init__(self, messages):
        self.messages = messages

    async def aiter_lines(self):
        for delta in self.messages:
            yield 'data: '+json.dumps({'choices':[{'index':0,'delta':delta}]})
        yield 'data: '+json.dumps({'choices':[{'index':0,'delta':{},'finish_reason':'stop'}]})
        yield 'data: [DONE]'


class ModelOutputBoundary(unittest.IsolatedAsyncioTestCase):
    async def test_provider_translates_reasoning_and_content_without_substitution(self):
        for answer in ('Glad you stopped by!', '¡Buenos días!', 'The result is 43.', 'I need to check this source.'):
            with self.subTest(answer=answer):
                stream=Response([{'reasoning_content':'synthetic private reasoning'},
                                 {'content':answer[:4]}, {'content':answer[4:]}])
                rows=[row async for row in events(stream)]
                self.assertEqual(''.join(row['message'].get('content','') for row in rows),answer)
                self.assertEqual(''.join(row['message'].get('thinking','') for row in rows),'synthetic private reasoning')
                self.assertTrue(rows[-1]['done'])
