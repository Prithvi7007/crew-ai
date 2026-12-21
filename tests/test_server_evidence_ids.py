"""Server-owned evidence selection: the model never reproduces source quotes."""
import json

import answer_grounding as g


def source(label,text,kind='mcp',name='public source',url=''):
    return {'label':label,'kind':kind,'name':name,'url':url,'text':text}


def packet(rows,capacity=16000):
    messages,p=g.review_request('Research the current releases','',rows,{},capacity,return_packet=True)
    visible=json.loads(messages[-1]['content'])['sources']
    assert all('label' not in row for row in visible)
    assert visible==[{k:v for k,v in row.items() if k!='label'} for row in p]
    return p


def first(p,label):
    return next(row['passages'][0]['id'] for row in p if row['label']==label)


def test_model_uses_only_server_ids_and_server_materializes_exact_text():
    rows=[source('M1','Title: Aster 2.9.0 is current\nLazy imports improve start-up.\u00a0URL: https://example.org/releases'),
          source('M2','Calypso 19.0 is the latest stable release. Parallel indexing.')]
    p=packet(rows)
    a,b=first(p,'M1'),first(p,'M2')
    result,reason=g.checked_evidence_review({'answer':f'Aster 2.9.0 adds lazy imports [{a}]. Calypso 19.0 adds indexing [{b}]. [Source](https://example.org/releases)'},p)
    assert reason is None
    assert result['answer']=='Aster 2.9.0 adds lazy imports [M1]. Calypso 19.0 adds indexing [M2]. [Source](https://example.org/releases)'
    assert result['evidence_ids']==[a,b]
    assert result['anchors'][0]['quote']==rows[0]['text']
    assert g.verify_evidence_receipt(result['answer'],result,rows)
    assert 'anchors' not in g.SCHEMA['properties']


def test_ids_are_current_packet_only_unknown_raw_source_and_mixed_ids_rejected():
    p=packet([source('M1','Aster stable.'),source('M2','Calypso stable.')])
    a=first(p,'M1')
    for answer in ('Result [E99999].','Result [M1].',f'Result [{a}, E99999].',
                   f'Result [{a}, M2].',f'Valid [{a}]. bogus [M1, E999].',f'Valid [{a}]. bogus [ E999 ].',
                   f'Valid [{a}]. bogus [M999, nope].',f'Valid [{a}]. bogus [e999].','Result without a reference.'):
        assert g.checked_evidence_review({'answer':answer},p)[1] is not None
    # A model cannot provide arbitrary quote or ID-mapping payload instead.
    assert g.checked_evidence_review({'answer':f'Result [{a}].','anchors':[{'label':'M1','quote':'Invented'}]},p)[1] is not None


def test_claim_scope_checks_stale_cross_cited_and_unreturned_urls():
    rows=[source('M1','Latest stable Aster release 2.9.0. Older 2.8.1.'),
          source('M2','Latest stable Calypso release 19.0.')]
    p=packet(rows);a,b=first(p,'M1'),first(p,'M2')
    for answer in (f'Aster 19.0 is the latest stable release [{a}]. Calypso is stable [{b}].',
                   f'Aster 2.8.1 is the latest stable release [{a}].',
                   f'Aster 9.9.9 [{a}].',f'Aster 2.9.0 [{a}]. [link](https://invented.example/)'):
        assert g.checked_evidence_review({'answer':answer},p)[1] is not None


def test_passage_ids_resolve_group_citations_and_offsets_without_duplicate_anchors():
    text='Start paragraph.\n'+'Actual feature statement. '*180+'\nEnd.'
    rows=[source('M1',text),source('W1','Additional evidence.',kind='web')]
    p=packet(rows,capacity=30000)
    assert len(p[0]['passages'])>1
    a,b=p[0]['passages'][0]['id'],p[0]['passages'][1]['id'];c=first(p,'W1')
    result,reason=g.checked_evidence_review({'answer':f'These features are supported [{a}, {b}; {c}]. More detail [{a}].'},p)
    assert reason is None and result['answer']=='These features are supported [M1, W1]. More detail [M1].'
    assert len(result['evidence_ids'])==3
    assert result['anchors'][1]['quote']==p[0]['passages'][1]['text']
    assert result['anchors'][1]['start']>0
    assert g.verify_evidence_receipt(result['answer'],result,rows)


def test_bounded_packet_proof_rejects_tampering_and_hidden_versions():
    rows=[source('M1','Visible feature. '+'x '*20000+' Hidden version 7.8.9.')]
    p=packet(rows,capacity=5000)
    a=first(p,'M1')
    assert 'Hidden version' not in json.dumps(p)
    assert g.checked_evidence_review({'answer':f'Version 7.8.9 [{a}].'},p)[1] is not None
    result,reason=g.checked_evidence_review({'answer':f'Visible feature [{a}].'},p)
    assert reason is None and g.verify_evidence_receipt(result['answer'],result,rows)
    for wrong in ({**result,'evidence_ids':['E999']},
                  {**result,'packet_sha256':'0'*64},
                  {**result,'evidence_answer':'Different claim [E1].'},
                  {**result,'anchors':[{**result['anchors'][0],'start':1}]}):
        assert not g.verify_evidence_receipt(result['answer'],wrong,rows)

def test_harmless_spacing_case_and_multiple_id_groups_normalize_without_changing_claim():
    rows=[source('M1','Actual first source.'),source('M2','Actual second source.')]
    p=packet(rows)
    result,reason=g.checked_evidence_review({'answer':'Both sources [ e1 ; E2 ].'},p)
    assert reason is None and result['answer']=='Both sources [M1, M2].'
    assert g.verify_evidence_receipt(result['answer'],result,rows)
