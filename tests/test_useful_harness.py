"""Regression cases for useful evidence-bounded responses and provenance."""
import answer_grounding as grounding
from engine_v2 import sufficiency
from agent_harness import MODEL_GUIDANCE, SYNTHESIS_GUIDANCE

def source(text, label='M1', name='fixture'):
    return {'kind':'mcp','label':label,'name':name,'text':text,'url':''}

def review(sources, sections, next_read=''):
    return grounding.checked_useful_review(
        {'sections':sections,'next_read':next_read},grounding.evidence_packet(sources))

def test_limitation_is_a_useful_answer_without_coverage_checklist():
    rows=[source('{"date":"2027-02-04","price":null,"reason":"No quote returned"}')]
    checked=review(rows,[{'text':'The provider returned no price quote for February 4. This does not establish that flights are unavailable.','sources':['M1']}])
    assert 'no price quote' in checked['answer']
    assert 'flights are unavailable' in checked['answer']
    assert '[M1]' in checked['answer']
    assert 'Still unverified' not in checked['answer']
    assert 'coverage' not in checked
    assert grounding.verify_section_receipt(checked['answer'],checked,rows)
    assert not sufficiency.useful_followup(checked['next_read'],'fresh',{},
        execution_stopped=False,read_available=True)

def test_broad_source_does_not_dump_unselected_links():
    rows=[source('\n'.join('https://example.org/route/'+str(i) for i in range(150)))]
    answer=review(rows,[{'text':'This source lists routes, but does not establish a fare for the selected date.','sources':['M1']}])
    assert '[M1]' in answer['answer']
    assert 'Source links:' not in answer['answer']
    assert grounding.verify_section_receipt(answer['answer'],answer,rows)

def test_invalid_section_cannot_erase_unrelated_supported_finding():
    rows=[source('Current stable version 4.7.3; state ready')]
    checked=review(rows,[{'text':'Stable version 4.7.3','sources':['M1']},
                         {'text':'Invented version 9.9.9','sources':['M1']},
                         {'text':'Invented receipt','sources':['M2']}])
    assert '4.7.3' in checked['answer'] and '9.9.9' not in checked['answer']
    assert 'Invented receipt' not in checked['answer']
    assert grounding.verify_section_receipt(checked['answer'],checked,rows)
    assert not grounding.verify_section_receipt(checked['answer']+' changed',checked,rows)

def test_material_read_requires_progress_and_authorization():
    for stopped,available,prior,expected in [
        (False,True,{},True),(True,True,{},False),(False,False,{},False),
        (False,True,{'basis':'same'},False),(False,True,{'basis':'old'},True)]:
        assert sufficiency.useful_followup('Look up missing date','same',prior,
            execution_stopped=stopped,read_available=available) is expected

def test_discussion_and_open_choices_are_not_missing_requirements():
    assert 'open-ended choice is not a missing parameter' in MODEL_GUIDANCE
    assert 'follow-up about a previous answer' in MODEL_GUIDANCE
    assert 'no per-requirement checklist' in SYNTHESIS_GUIDANCE
