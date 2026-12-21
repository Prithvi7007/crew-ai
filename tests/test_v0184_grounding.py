"""Regression tests for actual production Atlas/Python output failures."""
import re

import answer_grounding

import memory_context
import memory_store
from engine_v2 import runtime


def memory():
    return {'used':[{'id':1,'key':'project_atlas_budget','text':'Budget is $10,200','source_conversation_id':'atlas','source_message_id':7}],
            'episodes':[], 'mode':'auto'}


def web():
    return {'sources':[
        {'kind':'web','label':'W1','name':'Source releases','url':'https://www.python.org/downloads/source/','text':'Stable Releases · Python 3.14.11 - Dec. 8, 2026. Python 3.15.3 - Dec. 8, 2026.'},
        {'kind':'web','label':'W2','name':'Download Python','url':'https://www.python.org/downloads/','text':'Active Python releases · 3.16 pre-release · 3.15 bugfix · 3.14 bugfix'},
        {'kind':'web','label':'W4','name':'Python Releases for Windows','url':'https://www.python.org/downloads/windows/','text':'Latest Python 3 Release - Python 3.15.3. Stable Releases.'}],
        'external_attempts':[{'tool':'search_web','status':'returned'}], 'memory':{}}


def test_existing_citation_cannot_support_an_absent_version():
    evidence=web()
    answer=runtime.ground_answer('The latest stable version is Python 3.14.1 [W2].',evidence)
    assert not re.search(r'\b3\.14\.1\b',answer)
    assert evidence['verification']['synthesis_fallback']


def test_valid_version_with_matching_source_is_preserved():
    evidence=web()
    assert runtime.ground_answer('The latest stable version is Python 3.15.3 [W4].',evidence)=='The latest stable version is Python 3.15.3 [W4].'


def test_recalled_note_has_current_source_provenance_in_prompt():
    note=memory_context.note(memory()['used'])
    assert 'atlas' in note and 'source_conversation_id' in note
    assert 'current' in note.lower() and 'past' in note.lower()


def test_false_fresh_chat_disclaimer_is_not_published_with_recalled_memory():
    evidence={'sources':[],'memory':memory()}
    response=runtime.ground_answer("Each conversation starts fresh without memory of past discussions. Your budget is $10,200.",evidence)
    assert 'starts fresh without memory' not in response
    assert '$10,200' in response


def test_no_recall_does_not_invent_access():
    evidence={'sources':[],'memory':{'used':[],'episodes':[]}}
    answer="I don't have any recalled information about that project."
    assert runtime.ground_answer(answer,evidence)==answer


def test_review_requires_exact_evidence_for_every_web_citation_and_no_invented_urls():
    sources=web()['sources']
    correct={'answer':'Python 3.15.3 is latest [W4].','anchors':[{'label':'W4','quote':'Latest Python 3 Release - Python 3.15.3.'}]}
    assert answer_grounding.valid_review(correct,sources)
    assert not answer_grounding.valid_review({**correct,'anchors':[{'label':'W4','quote':'Python 3.14.1 is current'}]},sources)
    assert not answer_grounding.valid_review({**correct,'answer':'Python 3.14.11 is latest [W4].'},sources)
    assert not answer_grounding.valid_review({**correct,'answer':correct['answer']+' https://example.invalid/'},sources)
    assert not answer_grounding.valid_review({**correct,'answer':correct['answer']+' [W2]'},sources)


def test_a_real_citation_to_an_old_release_does_not_validate_absent_latest_claim():
    # No domain- or product-specific hardcoding.
    evidence={'sources':[{'kind':'web','label':'W1','name':'Release archive','text':'Aster 2.8.1 release notes'},
                         {'kind':'web','label':'W2','name':'Downloads','text':'Latest stable release - Aster 2.9.0.'}],
              'external_attempts':[{'tool':'search_web','status':'returned'}]}
    assert answer_grounding.web_version_supported('Aster 2.8.1 was released [W1].',evidence['sources'])
    assert not answer_grounding.web_version_supported('The latest stable release is Aster 2.8.1 [W1].',evidence['sources'])


def test_memory_repair_request_includes_scoped_memory_but_no_tool_schema():
    messages=answer_grounding.memory_review_request('What was the budget?', 'Each conversation starts fresh without memory of past discussions.',memory(),16000)
    assert len(messages)==2
    assert '10,200' in messages[1]['content'] and 'atlas' in messages[1]['content']
    assert 'tools' not in messages[1]
    assert answer_grounding.memory_review_request('Question','Draft',memory(),16) is None


def test_web_review_is_independent_of_a_known_bad_draft():
    # The actual Qwen4 reviewer found 3.15.3 but repeated the stale draft
    # 3.14.1 in a "correction to the draft" paragraph, invalidating its answer.
    message=answer_grounding.review_request('Find latest stable Python',
        'The latest stable release is Python 3.14.1 [W2].',
        web()['sources'],{},8192)
    assert message
    assert '3.14.1 [W2]' not in message[1]['content']
    assert '"draft"' not in message[1]['content']
    assert list(answer_grounding.SCHEMA['properties'])==['anchors','answer']


def test_quote_matches_retrieved_title_and_normalized_whitespace_without_invention():
    sources=[{'kind':'web','label':'W1','name':'Python Release Python 3.15.3',
              'url':'https://www.python.org/downloads/latest/python3.15/',
              'text':'The maintenance release contains around 423\u00a0bugfixes and build improvements.'}]
    payload={'answer':'Python 3.15.3 includes maintenance updates [W1].',
             'anchors':[{'label':'W1','quote':'Python Release Python 3.15.3'},
                        {'label':'W1','quote':'423 bugfixes and build improvements.'}]}
    assert answer_grounding.valid_review(payload,sources)
    payload['anchors'][1]['quote']='423 security vulnerabilities fixed'
    assert not answer_grounding.valid_review(payload,sources)
