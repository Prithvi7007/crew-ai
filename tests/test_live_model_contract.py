"""Protect the live acceptance contract from false positives and false negatives."""
import asyncio
import copy
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import unittest
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from live_model_contract import cursor, evidence_since, install_observer, request_metadata


MODEL = 'actual-model.gguf'


def plan_payload(thinking, review=False):
    aliases = ['read_alias', 'write_alias']
    # Historical v0.22 payload fixture. Keep negative observer tests without
    # importing the retired runtime planner or reintroducing it in production.
    row={'type':'object','properties':{
        'id':{'type':'string'},'source':{'type':'string'},'goal':{'type':'string'},
        'alias':{'enum':['',*aliases]},'arguments':{'type':['object','null']},
        'depends_on':{'type':'array','items':{'type':'string'}}},
        'required':['id','source','goal','alias','arguments','depends_on'],'additionalProperties':False}
    plan={'type':'object','properties':{
        'objectives':{'type':'array','items':row},
        'answer_requirements':{'type':'array','items':{'type':'string'}},
        'scope':{'type':'object','properties':{'servers':{'type':'array','items':{'enum':['fixture']}},
            'read_only':{'type':'boolean'},'wait_for_jobs':{'type':'boolean'}},
            'required':['servers','read_only','wait_for_jobs'],'additionalProperties':False}},
        'required':['objectives','answer_requirements','scope'],'additionalProperties':False}
    data = {'reviewed_tools': [
        {'alias': a, 'name': a, 'server': 'fixture', 'description': 'synthetic',
         'input_schema': {'type': 'object', 'properties': {}}} for a in aliases],
        'request': 'secret prompt must not appear in trace'}
    if review:
        data.update(reconciliation_boundary='completion',
                    accepted_objectives=[{'id':'g1','source':'secret prompt','goal':'Read'}],
                    observed_plan={'steps':[{'id':'g1','state':'complete'}]},
                    current_receipts=[{'tool':'read','status':'returned','result':{'value':'fixture'}}],
                    next_effect=None)
    return {'model': '/model/' + MODEL, 'chat_template_kwargs': {'enable_thinking': thinking},
            'response_format': {'type': 'json_schema', 'schema': plan},
            'messages': [{'role': 'user', 'content': json.dumps(data)}]}


class LiveContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.trace = Path(self.temp.name) / 'trace'

    def test_structured_plan_is_not_native_function_calling(self):
        for thinking in (False, True):
            with self.subTest(thinking=thinking):
                row = request_metadata(plan_payload(thinking), MODEL)
                self.assertEqual(row, {'model_verified': True, 'think': thinking,
                    'native_tools': False, 'reviewed_catalog_plan': True, 'plan_review': False})
                self.trace.write_text(json.dumps(row) + '\n')
                with self.trace.open('a') as out:
                    out.write(json.dumps(request_metadata(plan_payload(thinking, True), MODEL)) + '\n')
                proof = evidence_since(self.trace, 0, thinking, require_catalog=True)
                self.assertEqual(proof['reviewed_catalog_plans'], 2)
                self.assertEqual(proof['native_tool_requests'], 0)
                with self.assertRaisesRegex(ValueError, 'thinking mode'):
                    evidence_since(self.trace, 0, not thinking, require_catalog=True)

    def test_invalid_catalog_contract_cannot_pass(self):
        for damage in ('wrong_alias', 'wrong_goal', 'missing_schema', 'no_catalog',
                       'missing_description', 'duplicate_alias'):
            with self.subTest(damage=damage):
                p = plan_payload(True)
                schema = p['response_format']['schema']['properties']['objectives']['items']
                message = json.loads(p['messages'][-1]['content'])
                if damage == 'wrong_alias':
                    schema['properties']['alias']['enum'].append('not_reviewed')
                elif damage == 'wrong_goal':
                    schema['required'].append('g3')
                elif damage == 'missing_schema':
                    del message['reviewed_tools'][0]['input_schema']
                elif damage == 'no_catalog':
                    message['reviewed_tools'] = []
                elif damage == 'missing_description':
                    del message['reviewed_tools'][0]['description']
                elif damage == 'duplicate_alias':
                    message['reviewed_tools'].append(copy.deepcopy(message['reviewed_tools'][0]))
                p['messages'][-1]['content'] = json.dumps(message)
                row = request_metadata(p, MODEL)
                self.assertFalse(row['reviewed_catalog_plan'])
                self.trace.write_text(json.dumps(row) + '\n')
                with self.assertRaisesRegex(ValueError, 'reviewed catalog'):
                    evidence_since(self.trace, 0, True, require_catalog=True)

    def test_native_call_path_remains_distinct_from_adaptive_plan(self):
        p = plan_payload(False)
        p.pop('response_format')
        p['tools'] = [{'type': 'function', 'function': {'name': 'fixture_read'}}]
        row = request_metadata(p, MODEL)
        self.assertTrue(row['native_tools'])
        self.assertFalse(row['reviewed_catalog_plan'])
        self.trace.write_text(json.dumps(row) + '\n')
        self.assertEqual(evidence_since(self.trace, 0, False)['native_tool_requests'], 1)
        with self.assertRaisesRegex(ValueError, 'reviewed catalog'):
            evidence_since(self.trace, 0, False, require_catalog=True)

    def test_trace_only_records_valid_terminal_response_and_not_prior_runs(self):
        t = self.trace

        async def payload(thinking):
            return plan_payload(thinking)

        async def events(done):
            yield {'message': {'content': 'private response'}}
            if done:
                yield {'done': True}

        backend = SimpleNamespace(payload=payload, events=events)
        install_observer(backend, t, MODEL)

        async def exercise():
            await backend.payload(False)
            self.assertFalse(t.exists())
            self.assertTrue([event async for event in backend.events(False)])
            self.assertFalse(t.exists())
            await backend.payload(False)
            self.assertTrue([event async for event in backend.events(True)])
            pos = cursor(t)
            await backend.payload(True)
            self.assertTrue([event async for event in backend.events(True)])
            return pos

        pos = asyncio.run(exercise())
        self.assertNotIn('secret prompt', t.read_text())
        self.assertNotIn('private response', t.read_text())
        self.assertEqual(evidence_since(t, pos, True)['completed_requests'], 1)
        with self.assertRaisesRegex(ValueError, 'thinking mode'):
            evidence_since(t, pos, False, require_catalog=True)
        with self.assertRaisesRegex(ValueError, 'thinking mode'):
            evidence_since(t, cursor(t), True, require_catalog=True)

    def test_wrong_model_does_not_satisfy_contract(self):
        row = request_metadata(plan_payload(True), 'wrong.gguf')
        self.assertFalse(row['model_verified'])
        self.trace.write_text(json.dumps(row) + '\n')
        with self.assertRaisesRegex(ValueError, 'thinking mode'):
            evidence_since(self.trace, 0, True, require_catalog=True)


if __name__ == '__main__':
    unittest.main()
