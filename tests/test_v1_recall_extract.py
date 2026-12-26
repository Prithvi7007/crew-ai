"""Exact-value recall is an evidence-grounded output, not a narrative recap."""
import asyncio
import json
import inspect
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
import answer_grounding as grounding
import model_backend


class ExactRecallTests(unittest.TestCase):
    def setUp(self):
        self.memory = {'used': [
            {'id': 7, 'key': 'planning_reference_code',
             'text': 'The current planning reference code is BAI-PLAN-9081.'},
            {'id': 8, 'key': 'other_reference',
             'text': 'The other reference is BAI-OTHER-42.'},
        ], 'episodes': [
            {'conversation_id': 'planning', 'user_message_id': 1,
             'user_text': 'The old planning reference code is BAI-PLAN-1000.'},
        ]}
        self.rows = grounding.recall_rows(self.memory)

    def payload(self, answer='BAI-PLAN-9081', dispositions=('include', 'exclude', 'superseded')):
        return {'mode': 'extract', 'answer': answer, 'items': [
            {'label': label, 'disposition': disposition}
            for label, disposition in zip(('N1', 'N2', 'E1'), dispositions)]}

    def test_exact_current_note_span_renders_without_recap_or_appendix(self):
        result = grounding.checked_recall(self.payload(), self.rows,
            ordinary_answer='BAI-PLAN-9081')
        self.assertEqual(result, ('BAI-PLAN-9081', ['N1'], None))
        self.assertIn('extract', grounding.RECALL_SCHEMA['properties']['mode']['enum'])

    def test_extract_rejects_fabricated_or_previous_values_and_formatting(self):
        for answer in ('BAI-PLAN-1000', 'BAI-OTHER-42', 'BAI-PLAN-0000',
                       'Here is BAI-PLAN-9081', '**BAI-PLAN-9081**',
                       ' BAI-PLAN-9081 ', ''):
            with self.subTest(answer=answer):
                result, selected, reason = grounding.checked_recall(self.payload(answer), self.rows)
                self.assertIsNone(result)
                self.assertEqual(selected, [])
                self.assertEqual(reason, 'invalid_exact_recall_span')

    def test_extract_never_selects_historical_episode_or_multiple_notes(self):
        for dispositions, answer in (
            (('exclude', 'exclude', 'include'), 'BAI-PLAN-1000'),
            (('include', 'include', 'superseded'), 'BAI-PLAN-9081'),
            (('context', 'exclude', 'superseded'), 'BAI-PLAN-9081'),
        ):
            with self.subTest(dispositions=dispositions):
                result, selected, reason = grounding.checked_recall(
                    self.payload(answer, dispositions), self.rows)
                self.assertIsNone(result)
                self.assertEqual(selected, [])
                self.assertEqual(reason, 'invalid_exact_recall_selection')

    def test_extract_rejects_unrequested_replacement_of_document_work(self):
        # When files or local computation form the answer, a memory reviewer
        # does not have the full evidence and cannot substitute a bare value.
        self.assertIn('allow_extract', inspect.signature(grounding.checked_recall).parameters)
        result = grounding.checked_recall(self.payload(), self.rows,
            ordinary_answer='The attached report contains 87 transactions.',
            allow_extract=False)
        self.assertIsNone(result[0])
        self.assertEqual(result[2], 'exact_recall_not_allowed')

    def test_extract_cannot_replace_a_substantive_memory_only_draft(self):
        original = 'The reference is BAI-PLAN-9081. Here are the requested schedule choices and tradeoffs.'
        result = grounding.checked_recall(self.payload(), self.rows,
                                          ordinary_answer=original)
        self.assertEqual(result, (None, [], 'exact_recall_draft_mismatch'))

    def test_review_packet_marks_extract_unavailable_for_mixed_work(self):
        self.assertIn('allow_extract', inspect.signature(grounding.recall_request).parameters)
        review = grounding.recall_request('Analyze the attached report.', self.memory, 16000,
                                          allow_extract=False)
        self.assertIs(json.loads(review[-1]['content'])['exact_extract_allowed'], False)

    def test_extract_does_not_promote_historical_citation_to_current_source(self):
        rows = grounding.recall_rows({'used': [{'text': 'Archived label [F1].'}]})
        payload = {'mode': 'extract', 'answer': '[F1]',
                   'items': [{'label': 'N1', 'disposition': 'include'}]}
        result, _, reason = grounding.checked_recall(payload, rows)
        self.assertIsNone(result)
        self.assertEqual(reason, 'invalid_exact_recall_span')

    def test_answer_affecting_recall_review_uses_requested_mode_in_transport(self):
        # Inspect the actual HTTP request built by the real model adapter.
        # Only the remote provider transport is synthetic.
        self.assertTrue(callable(getattr(grounding, 'complete_recall_review', None)),
                        'A recall-specific answer-affecting review adapter is required')
        review = grounding.recall_request('Return only my current reference code.',
                                          self.memory, 16000)
        expected = self.payload()
        sent = []
        def handler(request):
            sent.append(json.loads(request.content))
            event = {'message': {'content': json.dumps(expected)},
                     'done': True, 'eval_count': 21}
            return httpx.Response(200, text=json.dumps(event) + '\n')
        real_client = httpx.AsyncClient
        with patch.dict(os.environ, {'CREW_INFERENCE_PROVIDER': 'ollama'}), patch.object(
            model_backend.httpx, 'AsyncClient',
            lambda **kwargs: real_client(transport=httpx.MockTransport(handler))
        ):
            for think in (False, True):
                req = SimpleNamespace(model='fixture', context=16384, output_tokens=2048, think=think)
                data, usage = asyncio.run(grounding.complete_recall_review(
                    'http://fixture', req, review, 2048))
                self.assertEqual(data, expected)
                self.assertEqual(usage['eval_count'], 21)
                self.assertIs(sent[-1]['think'], think)
                self.assertEqual(sent[-1]['format'], grounding.RECALL_SCHEMA)
        self.assertEqual(len(sent), 2)

    def test_qwen_betelgeuse_recall_review_preserves_mode_through_sse(self):
        review = grounding.recall_request('Return only my current reference code.',
                                          self.memory, 16000)
        expected = self.payload()
        sent = []
        filename = 'Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf'

        def handler(request):
            self.assertEqual(request.url.host, '127.0.0.1')
            if request.url.path == '/v1/models':
                return httpx.Response(200, json={'data': [{'id': filename}]})
            if request.url.path == '/props':
                return httpx.Response(200, json={'default_generation_settings': {'n_ctx': 32768}})
            self.assertEqual(request.url.path, '/v1/chat/completions')
            sent.append(json.loads(request.content))
            event = {'choices': [{'index': 0, 'delta': {'content': json.dumps(expected)},
                                   'finish_reason': 'stop'}],
                     'usage': {'completion_tokens': 21, 'prompt_tokens': 42}}
            return httpx.Response(200, text='data: ' + json.dumps(event) +
                                  '\n\ndata: [DONE]\n\n',
                                  headers={'Content-Type': 'text/event-stream'})

        real_client = httpx.AsyncClient
        with patch.dict(os.environ, {'CREW_INFERENCE_PROVIDER': 'betelgeuse',
                        'BETELGEUSE_URL': 'http://127.0.0.1:18080',
                        'BETELGEUSE_MODEL_FILENAME': filename}), patch.object(
            model_backend.httpx, 'AsyncClient',
            lambda **kwargs: real_client(transport=httpx.MockTransport(handler))
        ):
            for think in (False, True):
                req = SimpleNamespace(model='qwen4:latest', context=16384,
                                      output_tokens=2048, think=think)
                data, usage = asyncio.run(grounding.complete_recall_review(
                    'http://fixture', req, review, 2048))
                self.assertEqual(data, expected)
                self.assertEqual(usage['eval_count'], 21)
                self.assertIs(sent[-1]['chat_template_kwargs']['enable_thinking'], think)
                self.assertEqual(sent[-1]['response_format'],
                                 {'type': 'json_schema', 'schema': grounding.RECALL_SCHEMA})
        self.assertEqual(len(sent), 2)


if __name__ == '__main__':
    unittest.main()
