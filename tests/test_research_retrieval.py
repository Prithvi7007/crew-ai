import copy

import pytest

from research_retrieval import retrieve


def chunk(sid, locator, text):
    return {'source_id': sid, 'name': sid + '.txt', 'locator': locator, 'text': text}


def test_relevance_metadata_and_unique_locators():
    chunks = [chunk('a', 'lines 1-2', 'unrelated'), chunk('b', 'page 2', 'Revenue forecasts'),
              chunk('b', 'page 2', 'Revenue forecasts'), chunk('c', 'lines 4-5', 'revenue')]
    original = copy.deepcopy(chunks)
    result = retrieve(chunks, 'REVENUE forecasts', 1000)
    assert result[0] == chunks[1]
    assert len({(x['source_id'], x['locator']) for x in result}) == len(result)
    assert chunks == original


def test_relevant_multifile_coverage_before_repeat_file():
    chunks = [chunk('a', '1', 'sales sales'), chunk('a', '2', 'sales'), chunk('b', '1', 'sales'), chunk('c', '1', 'other')]
    result = retrieve(chunks, 'sales', 100)
    assert [x['source_id'] for x in result[:2]] == ['a', 'b']


@pytest.mark.parametrize('budget', [1, 2, 3, 5, 7, 13, 30])
def test_utf8_budget_and_stable_fallback(budget):
    chunks = [chunk('a', '1', '😀é hello'), chunk('b', '2', '東京')]
    result = retrieve(chunks, 'no-match', budget)
    assert sum(len(x['text'].encode()) for x in result) <= budget
    assert all(x['text'] for x in result)
    assert retrieve(chunks, 'no-match', budget) == result


def test_bad_budget_and_empty_chunks():
    with pytest.raises(ValueError):
        retrieve([], '', 0)
    assert retrieve([chunk('a', '1', '')], '', 10) == []


def test_relevant_text_at_end_of_long_pdf_page_survives_budget():
    text = 'Introduction without the requested numbers. ' * 200 + 'Revenue forecast: 42 million.'
    result = retrieve([chunk('a', 'page 2', text)], 'What is the revenue forecast?', 1000)
    assert 'Revenue forecast: 42 million.' in result[0]['text']
    assert result[0]['locator'] == 'page 2'
    assert len(result[0]['text'].encode()) <= 1000
