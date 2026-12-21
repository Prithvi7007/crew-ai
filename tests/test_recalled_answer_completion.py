"""Verified, infrastructure-managed recall synthesis at the answer boundary."""
import json

import answer_grounding as grounding


def packet():
    return {'mode':'auto','used':[
        {'id':7,'key':'project atlas manager','text':'Sarah is the project manager','source_conversation_id':'atlas'},
        {'id':8,'key':'project atlas budget','text':'Budget is $10,200','source_conversation_id':'atlas'},
        {'id':9,'key':'project atlas deadline','text':'Deadline is April 1','source_conversation_id':'atlas'},
        {'id':10,'key':'project atlas scope','text':"We're building a forecasting application.",'source_conversation_id':'atlas'},
        {'id':11,'key':'project comet manager','text':'Jamie is the coordinator','source_conversation_id':'comet'},
    ],'episodes':[{'conversation_id':'atlas','user_message_id':5,'user_text':'The budget was $8,500 and the deadline was March 15.'}]}


def test_recall_request_is_independent_of_an_incomplete_draft_and_supplies_all_labels():
    messages=grounding.recall_request('Remind me what we settled on for the forecasting initiative.',packet(),16000,
                                      history=[{'role':'user','content':'An unrelated historical detail'}])
    data=json.loads(messages[-1]['content'])
    assert [r['label'] for r in data['recall']]==['N1','N2','N3','N4','N5','E1']
    assert data['recall'][1]['text']=='Budget is $10,200'
    assert 'draft' not in data
    assert 'tools' not in data
    assert grounding.recall_request('Question',packet(),16) is None


def test_recall_answer_is_rendered_from_selected_exact_evidence_not_incomplete_model_prose():
    messages=grounding.recall_request('Who leads, what budget, when due?',packet(),16000)
    rows=json.loads(messages[-1]['content'])['recall']
    result={'mode':'recall','answer':'Sarah leads. The budget was $8,500.','items':[
        {'label':label,'disposition':disposition} for label,disposition in
        [('N1','include'),('N2','include'),('N3','include'),('N4','context'),('N5','exclude'),('E1','superseded')]]}
    response,selected,reason=grounding.checked_recall(result,rows)
    assert reason is None and selected==['N1','N2','N3','N4']
    assert all(value in response for value in ('Sarah','10,200','April 1','forecasting'))
    assert not any(value in response for value in ('8,500','March 15','Jamie'))


def test_incomplete_duplicate_and_invented_memory_decisions_are_rejected():
    rows=grounding.recall_rows(packet())
    decisions=[{'label':r['label'],'disposition':'include'} for r in rows]
    for items in (decisions[:-1], decisions+[decisions[0]],
                  [{**decisions[0],'label':'N999'},*decisions[1:]]):
        assert grounding.checked_recall({'mode':'recall','answer':'','items':items},rows)[2] is not None
    assert grounding.checked_recall({'mode':'recall','answer':'','items':[
        {**i,'disposition':'exclude'} for i in decisions]},rows)[2] is not None


def test_recalled_hypothetical_question_retains_original_user_context_not_assistant_claim():
    memory={'episodes':[{'conversation_id':'case','user_message_id':1,
                        'user_text':'Imagine a patient with A1C 6 on GLP1 for weight loss; stable A1C. Is this diabetes?',
                        'answer':'The patient definitely has diabetes.'}]}
    rows=grounding.recall_rows(memory)
    response,_,reason=grounding.checked_recall({'mode':'recall','answer':'Your diabetes diagnosis is confirmed.',
        'items':[{'label':'E1','disposition':'include'}]},rows)
    assert reason is None and 'Imagine a patient' in response and 'GLP1' in response
    assert 'definitely has diabetes' not in response and 'Your diabetes' not in response


def test_general_answer_does_not_restore_superseded_memory_or_irrelevant_context():
    rows=grounding.recall_rows(packet())
    decisions=[{'label':r['label'],'disposition':'exclude'} for r in rows]
    decisions[0]['disposition']='include'
    decisions[1]['disposition']='superseded'
    response,selected,reason=grounding.checked_recall({'mode':'answer','answer':'The revised budget is $12,000.',
        'items':decisions},rows)
    assert reason is None and selected==['N1']
    assert '12,000' in response and 'Sarah' in response
    assert '10,200' not in response and 'Jamie' not in response and '8,500' not in response


def test_explicit_prior_question_survives_same_conversation_context_note():
    memory={'used':[{'text':'Discussed clinical examples','source_conversation_id':'case'}],
            'episodes':[{'conversation_id':'case','user_text':'Imagine a patient with A1C 6 on GLP1 for weight loss.'}]}
    rows=grounding.recall_rows(memory)
    response,selected,reason=grounding.checked_recall({'mode':'recall','answer':'','items':[
        {'label':'N1','disposition':'context'},{'label':'E1','disposition':'include'}]},rows)
    assert reason is None and selected==['N1','E1']
    assert 'A1C 6 on GLP1' in response


def test_ordinary_document_analysis_is_not_replaced_by_memory_only_review():
    rows=grounding.recall_rows({'used':[{'text':'User likes short answers'}]})
    original='The attached quarterly report shows 1,452 sales and $26,123 net revenue.'
    payload={'mode':'answer','answer':'I cannot see the report.',
             'items':[{'label':'N1','disposition':'context'}]}
    response,selected,reason=grounding.checked_recall(payload,rows,ordinary_answer=original)
    assert response==original and selected==[] and reason is None


def test_ordinary_long_chat_answer_retains_summarized_context_and_adds_requested_memory():
    rows=grounding.recall_rows({'used':[{'text':'Sarah is the project manager'}]})
    original='The 57th prior step yielded 102 distinct categories. Next, run the forecast.'
    payload={'mode':'answer','answer':'',
             'items':[{'label':'N1','disposition':'include'}]}
    response,selected,reason=grounding.checked_recall(payload,rows,ordinary_answer=original)
    assert response.startswith(original) and 'Sarah is the project manager' in response
    assert selected==['N1'] and reason is None
