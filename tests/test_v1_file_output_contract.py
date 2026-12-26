"""File-only exact scalar responses retain source provenance out of band."""
import copy
import hashlib
import unittest

import research_chat
import response_contract


INDEXED = {
    'kind': 'file', 'label': 'F1', 'source_id': 'fixture-file-1',
    'name': 'attendance.txt', 'locator': 'lines 1-2',
    'text': 'Project attendance allocation reference code: BAI-ATTEND-62840\n',
    'knowledge_ref': {'file_id': 'fixture-file-1', 'version': 3,
                      'sha256': 'a' * 64, 'parser': 'fixture-parser'}
}
QUESTION = 'What is the project attendance allocation reference code? Return only the exact code.'
CODE = 'BAI-ATTEND-62840'


class FileOutputContractTests(unittest.TestCase):
    def evidence(self, *sources):
        return {'sources': copy.deepcopy(list(sources) or [INDEXED]), 'warnings': [], 'python': []}

    def finalize(self, question, answer, evidence):
        self.assertTrue(callable(getattr(response_contract, 'finalize_file_output', None)),
                        'A file-output finalization contract is required')
        return response_contract.finalize_file_output(question, answer, evidence)

    def test_indexed_exact_value_preserves_source_metadata_not_inline_citation(self):
        evidence = self.evidence()
        result = self.finalize(QUESTION, CODE + ' [F1]', evidence)
        self.assertEqual(result, CODE)
        self.assertEqual(evidence['sources'], [INDEXED])
        receipt = evidence['exact_file_output']
        self.assertEqual(receipt['status'], 'literal_span_checked')
        self.assertEqual(receipt['source_label'], 'F1')
        self.assertEqual(receipt['source_id'], 'fixture-file-1')
        self.assertEqual(receipt['locator'], 'lines 1-2')
        self.assertEqual(receipt['knowledge_ref'], INDEXED['knowledge_ref'])
        self.assertEqual(receipt['answer_sha256'], hashlib.sha256(CODE.encode()).hexdigest())
        self.assertEqual(receipt['excerpt_sha256'], hashlib.sha256(INDEXED['text'].encode()).hexdigest())
        self.assertEqual(INDEXED['text'][receipt['span_start']:receipt['span_end']], CODE)

    def test_bare_exact_direct_attachment_keeps_source_identity(self):
        source = {'kind': 'file', 'label': 'F1', 'source_id': 'direct-fixture',
                  'name': 'reserve.txt', 'locator': 'lines 1-1',
                  'text': 'reserve_code=BAI-RESERVE-71629\n'}
        evidence = self.evidence(source)
        result = self.finalize('What is the exact reserve code in the provided file? Return only the code (no citation or explanation).',
                               'BAI-RESERVE-71629', evidence)
        self.assertEqual(result, 'BAI-RESERVE-71629')
        self.assertEqual(evidence['exact_file_output']['source_id'], 'direct-fixture')
        self.assertNotIn('knowledge_ref', evidence['exact_file_output'])
        self.assertEqual(evidence['sources'], [source])

    def test_ordinary_answer_retains_inline_citation_and_content(self):
        evidence = self.evidence()
        answer = 'The project attendance code is ' + CODE + ' [F1].'
        result = self.finalize('What is the attendance allocation reference code? Please explain.',
                               answer, evidence)
        self.assertEqual(result, answer)
        self.assertNotIn('exact_file_output', evidence)

    def test_invalid_or_nonliteral_citation_is_not_laundered_into_exact_output(self):
        for answer in (CODE + ' [F99]', 'BAI-ATTEND-00000 [F1]',
                       'It is ' + CODE + ' [F1]', CODE + ' [F1, F99]',
                       CODE + ' [F1].', CODE + ' [W1]'):
            with self.subTest(answer=answer):
                evidence = self.evidence()
                self.assertEqual(self.finalize(QUESTION, answer, evidence), answer)
                self.assertNotIn('exact_file_output', evidence)

    def test_ambiguous_bare_value_requires_unique_source(self):
        source2 = {**INDEXED, 'label': 'F2', 'source_id': 'duplicate',
                   'knowledge_ref': {**INDEXED['knowledge_ref'], 'file_id': 'duplicate'}}
        evidence = self.evidence(INDEXED, source2)
        self.assertEqual(self.finalize(QUESTION, CODE, evidence), CODE)
        self.assertNotIn('exact_file_output', evidence)
        # A model citation to one actual matching source resolves the ambiguity.
        self.assertEqual(self.finalize(QUESTION, CODE+' [F1]', evidence), CODE)
        self.assertEqual(evidence['exact_file_output']['source_id'], 'fixture-file-1')

    def test_suffix_that_is_literal_source_data_is_not_stripped(self):
        source = {**INDEXED, 'text': 'Stored literal: ' + CODE + ' [F1]'}
        evidence = self.evidence(source)
        self.assertEqual(self.finalize(QUESTION, CODE+' [F1]', evidence), CODE+' [F1]')
        self.assertNotIn('exact_file_output', evidence)

    def test_non_file_or_tool_results_never_use_file_only_output_contract(self):
        for evidence in (
            self.evidence(INDEXED, {'kind': 'web', 'label': 'W1', 'text': 'Current info'}),
            {**self.evidence(), 'external_attempts': [{'status': 'error'}]},
            {**self.evidence(), 'python': [{'stdout': '42'}]},
        ):
            with self.subTest(evidence=evidence):
                self.assertEqual(self.finalize(QUESTION, CODE+' [F1]', evidence), CODE+' [F1]')
                self.assertNotIn('exact_file_output', evidence)

    def test_source_context_specifies_default_citations_and_literal_output_exception(self):
        message = research_chat.context_message([INDEXED], [], [], False)['content']
        self.assertIn('cite', message.lower())
        self.assertIn('exact', message.lower())
        self.assertIn('source panel', message.lower())


    def test_parser_index_and_real_prepare_bind_exact_output_for_indexed_and_direct_files(self):
        import asyncio
        import os
        import sqlite3
        from types import SimpleNamespace
        from unittest.mock import patch
        from crew_core.contracts import Scope
        import knowledge_store
        import memory_semantic
        import research_store
        import workspace_store
        from v1_migrations import migrate

        conn = sqlite3.connect(':memory:')
        conn.row_factory = sqlite3.Row
        self.addCleanup(conn.close)
        conn.execute('PRAGMA foreign_keys=ON')
        conn.executescript('CREATE TABLE conversations(id TEXT PRIMARY KEY);'
                           'CREATE TABLE messages(id INTEGER PRIMARY KEY);')
        research_store.schema(conn)
        workspace_store.schema(conn)
        migrate(conn)
        scope = Scope(profile_id='primary', project_id='personal',
                      actor_id='one', permission_version='review')
        raw = b'Project attendance allocation reference code: BAI-ATTEND-62840\n'
        with conn:
            uploaded = research_store.put(conn, 'attendance.txt', raw,
                                          research_store.extract('attendance.txt', raw))
            workspace_store.attach(conn, 'file', uploaded['id'], 'personal')
            indexed = knowledge_store.index(conn, scope, uploaded['id'])
        expected_ref = {'file_id': uploaded['id'], 'version': 1,
                        'sha256': hashlib.sha256(raw).hexdigest(),
                        'parser': 'research-store-v1'}
        self.assertEqual({k: indexed[k] for k in expected_ref}, expected_ref)
        request = SimpleNamespace(project_id='personal', file_ids=[], tool_mode='auto',
                                  context=16384, output_tokens=2048, web_search=False,
                                  python=False, content=QUESTION,
                                  _plan={'instructions': '', 'enabled': ['files'], 'plugins': [],
                                         'routing': {'semantic_candidates': []}})
        embed_calls = []

        async def embedded(endpoint, model, texts):
            embed_calls.append((endpoint, model, texts))
            return [[1.0, 0.0] for _ in texts]

        # The actual parser, scoped index, retrieval and prompt preparation
        # run against in-memory SQLite. Only the CPU embedding service is
        # synthetic; any attempted network client creation fails this test.
        with patch.dict(os.environ, {'CREW_MEMORY_EMBED_URL': 'http://127.0.0.1:18181',
                                     'CREW_MEMORY_EMBED_MODEL': 'synthetic-embed'}), patch.object(
            memory_semantic, 'embeddings', embedded
        ), patch('httpx.AsyncClient', side_effect=AssertionError('Unexpected network access')):
            evidence, inputs, messages = asyncio.run(
                research_chat.prepare(request, conn, [], knowledge_scope=scope))
            self.assertEqual(evidence['knowledge']['retrieval'], 'local_hybrid_bounded')
            self.assertEqual(len(embed_calls), 1)
            endpoint, model, texts = embed_calls[0]
            self.assertEqual(endpoint, 'http://127.0.0.1:18181')
            self.assertEqual(model, 'synthetic-embed')
            self.assertEqual(texts[0], QUESTION)
            self.assertIn(CODE, texts[1])
            self.assertEqual(inputs, [])
            self.assertTrue(any(CODE in m['content'] for m in messages))
            source, = evidence['sources']
            self.assertEqual(source['kind'], 'file')
            self.assertEqual(source['label'], 'F1')
            self.assertEqual(source['locator'], 'lines 1-1')
            self.assertEqual(source['source_id'], uploaded['id'])
            self.assertEqual(source['knowledge_ref'], expected_ref)
            self.assertEqual(evidence['knowledge']['refs'], [expected_ref])
            # Match the V2 prepare boundary before any native tool dispatch.
            evidence.update(mcp=[], tool_receipts=[], external_attempts=[])
            self.assertEqual(self.finalize(QUESTION, CODE+' [F1]', evidence), CODE)
            receipt = evidence['exact_file_output']
            self.assertEqual(receipt['knowledge_ref'], expected_ref)
            self.assertEqual(source['text'][receipt['span_start']:receipt['span_end']], CODE)
            knowledge_store.revalidate(conn, scope, evidence['knowledge']['refs'])

            # The same real file, explicitly selected rather than retrieved
            # from the optional index, retains its own direct provenance.
            direct_request = SimpleNamespace(**{**vars(request), 'file_ids': [uploaded['id']],
                                                'tool_mode': 'manual'})
            direct, _, _ = asyncio.run(
                research_chat.prepare(direct_request, conn, [], knowledge_scope=scope))
            self.assertEqual(len(embed_calls), 1)
            self.assertNotIn('knowledge', direct)
            direct_source, = direct['sources']
            self.assertEqual(direct_source['kind'], 'file')
            self.assertEqual(direct_source['source_id'], uploaded['id'])
            self.assertEqual(direct_source['locator'], 'lines 1-1')
            self.assertEqual(self.finalize(QUESTION, CODE+' [F1]', direct), CODE)
            self.assertNotIn('knowledge_ref', direct['exact_file_output'])
            self.assertEqual(direct['exact_file_output']['source_id'], uploaded['id'])


if __name__ == '__main__':
    unittest.main()
