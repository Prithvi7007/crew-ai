"""Regression: provider-agnostic final synthesis uses current receipt evidence."""
import json
import answer_grounding as grounding
from engine_v2 import runtime


def source(label, text, *, kind='mcp', name='connector_read', url=''):
    return {'kind':kind,'label':label,'name':name,'url':url,'text':text}


def mcp(label, text, **extra):
    return source(label,json.dumps({'content':[{'type':'text','text':text}],
                  'structuredContent':None,'isError':False,**extra}))


def test_actual_exa_style_receipt_links_and_exact_decoded_quotes():
    rows=[mcp('M1','Title: Release notes\nURL: https://vendor.example/releases/2.9.0/\nLatest stable release: Aster 2.9.0.\nNew lazy loading improves startup.')]
    response={'answer':'Aster 2.9.0 adds lazy loading [M1]. [Release notes](https://vendor.example/releases/2.9.0/)',
              'anchors':[{'label':'M1','quote':'Latest stable release: Aster 2.9.0.\nNew lazy loading improves startup.'}]}
    assert grounding.valid_review(response,rows)
    request=grounding.review_request('Find the latest release', 'wrong answer',rows,{},16000)
    assert json.loads(request[1]['content'])['sources'][0]['passages'][0]['text'].startswith('Title: Release notes\nURL:')
    assert not grounding.valid_review({**response,'answer':response['answer'].replace('vendor.example','invented.example')},rows)
    assert not grounding.valid_review({**response,'answer':response['answer'].replace('2.9.0 adds','2.8.0 adds')},rows)
    assert not grounding.valid_review({**response,'answer':'Aster 2.9.0 [M2].'},rows)


def test_mixed_sources_require_matching_anchor_for_every_external_citation():
    rows=[mcp('M1','Aster 2.9.0 is the current stable release.'),
          source('G1','{"version":"4.2.1","feature":"checkpoint"}',kind='github'),
          source('W1','Calypso 7.1.2 is available.',kind='web',url='https://example.org/downloads')]
    result={'answer':'Aster 2.9.0 [M1]. Repository version 4.2.1 supports checkpoint [G1]. Calypso 7.1.2 [W1].',
            'anchors':[{'label':'M1','quote':'Aster 2.9.0 is the current stable release.'},
                       {'label':'G1','quote':'"version":"4.2.1","feature":"checkpoint"'},
                       {'label':'W1','quote':'Calypso 7.1.2 is available.'}]}
    assert grounding.valid_review(result,rows)
    assert not grounding.valid_review({**result,'anchors':result['anchors'][1:]},rows)
    assert not grounding.valid_review({**result,'answer':result['answer'].replace('[M1]','[G1]')},rows)
    assert not grounding.valid_review({'answer':'The tool worked.','anchors':[]},rows)


def test_mcp_metadata_binary_and_empty_results_not_grounding_evidence():
    rows=[mcp('M1','Actual text', _meta={'url':'https://private.example/hidden'},
              content=[{'type':'text','text':'Actual text'}, {'type':'image','data':'not-text'},
                       {'type':'resource_link','uri':'https://not-evidence.example/file'}]),
          source('M2',json.dumps({'content':[],'structuredContent':None,'isError':False})),
          source('M3',json.dumps({'content':[{'type':'text','text':'Error is not a source'}],'isError':True}))]
    views=grounding.source_views(rows)
    assert len(views)==1 and views[0]['text']=='Actual text'
    result={'answer':'The actual text [M1]. https://private.example/hidden','anchors':[{'label':'M1','quote':'Actual text'}]}
    assert not grounding.valid_review(result,rows)
    assert not grounding.valid_review({'answer':'Error [M3].','anchors':[{'label':'M3','quote':'Error is not a source'}]},rows)


def test_two_independent_mcp_versions_reconciled_and_not_cross_cited():
    rows=[mcp('M1','Latest stable Aster 2.9.0. Previous 2.8.1.'),mcp('M2','Calypso version 7.1.2 is stable.')]
    result={'answer':'Aster 2.9.0 is latest [M1]. Calypso 7.1.2 is the current release [M2].',
            'anchors':[{'label':'M1','quote':'Latest stable Aster 2.9.0.'},{'label':'M2','quote':'Calypso version 7.1.2 is stable.'}]}
    assert grounding.valid_review(result,rows)
    assert not grounding.valid_review({**result,'answer':'Aster 2.9.0 [M2]. Calypso 7.1.2 [M1].'},rows)


def test_revision_reviewer_does_not_accept_urls_from_previous_chat():
    rows=[mcp('M1','Aster release is stable. Visit https://vendor.example/current')]
    messages,packet=grounding.review_request('Find current release','wrong',rows,{},12000,
             history=[{'role':'assistant','content':'Previous source https://vendor.example/old'}],return_packet=True)
    payload={'answer':'Aster release is stable [M1]. https://vendor.example/old',
             'anchors':[{'label':'M1','quote':'Aster release is stable.'}]}
    assert not grounding.valid_review(payload,grounding.prepared_evidence_sources(packet))


def test_all_connector_kinds_trigger_shared_synthesis_but_empty_does_not():
    for kind,label in [('github','G1'),('web','W1'),('mcp','M1')]:
        assert grounding.external_sources({'sources':[source(label,'actual',kind=kind)]})
    assert not grounding.external_sources({'sources':[source('F1','file',kind='file')]})
    assert not grounding.external_sources({'sources':[mcp('M1','',content=[])]})


def test_mcp_current_version_cannot_be_replaced_with_older_archived_version():
    rows=[mcp('M1','Latest stable Aster 2.9.0. Older Aster 2.8.1.')]
    result={'answer':'The latest stable version is Aster 2.8.1 [M1].',
            'anchors':[{'label':'M1','quote':'Older Aster 2.8.1.'}]}
    assert not grounding.valid_review(result,rows)


def test_validation_uses_only_source_excerpt_actually_supplied_to_model():
    rows=[mcp('M1','Current value is visible. '+'x '*20000+'Hidden version 7.8.9.')]
    request,packet=grounding.review_request('What is the value?','draft',rows,{},5000,return_packet=True)
    supplied=grounding.prepared_evidence_sources(packet)
    assert 'Hidden version' not in supplied[0]['text']
    payload={'answer':'Version 7.8.9 [M1].','anchors':[{'label':'M1','quote':'Hidden version 7.8.9.'}]}
    assert grounding.valid_review(payload,rows)
    assert not grounding.checked_review(payload,supplied,prepared=True)[0]


def test_ground_answer_empty_acknowledged_mcp_receipt_does_not_mint_success():
    evidence={'sources':[mcp('M1','',content=[])],
              'external_attempts':[{'tool':'empty','status':'returned'}]}
    answer=runtime.ground_answer('Imaginary answer [M1].',evidence)
    assert 'Imaginary' not in answer
    assert evidence['verification']['status']=='no_result'


def test_complete_markdown_destination_cannot_smuggle_invented_link():
    rows=[mcp('M1','Result exists. URL: https://good.example/path')]
    valid={'answer':'Result exists [M1]. [Open](https://good.example/path)',
           'anchors':[{'label':'M1','quote':'Result exists.'}]}
    assert grounding.valid_review(valid,rows)
    for url in ('HTTPS://bad.example/','https://good.example/path[extra]','https:/bad.example/'):
        assert not grounding.valid_review({**valid,'answer':f'Result exists [M1]. [Open]({url})'},rows)


def test_short_explicit_version_is_checked_without_treating_decimal_as_version():
    rows=[mcp('M1','Actual release 19.0.')]
    valid={'answer':'Current release: 19.0 [M1]. Calculation: 2.5.',
           'anchors':[{'label':'M1','quote':'Actual release 19.0.'}]}
    assert grounding.valid_review(valid,rows)
    assert not grounding.valid_review({**valid,'answer':'Current release: 99.0 [M1].'},rows)


def test_mixed_external_and_python_synthesis_preserves_text_not_binary_or_code():
    rows=[mcp('M1','Actual resource.')]
    local=[{'stdout':'323','stderr':'','exit_code':0,'timed_out':False,'code':'private input',
            'artifacts':[{'name':'report.pdf','size':42,'data':'base64-secret'}]}]
    prompt=grounding.review_request('Compare result with calculations and report','draft',rows,{},12000,
                                    local_results=local)
    payload=json.loads(prompt[1]['content'])
    assert payload['local_execution_results'][0]['stdout']=='323'
    assert payload['local_execution_results'][0]['artifacts']==[{'name':'report.pdf','size':42}]
    assert 'private input' not in prompt[1]['content'] and 'base64-secret' not in prompt[1]['content']


def test_exact_cited_version_anchors_completed_from_already_supplied_receipt():
    # A synthesis can quote actual features but omit the literal version
    # from its selected quotes. The exact version still appears in its own
    # cited source, not only in an unrelated result.
    rows=[mcp('M1','Current stable Aster 2.9.0. Lazy imports reduce startup time.'),
          mcp('M2','Calypso 7.1.2 is the current release. Parallel indexing reduces build time.')]
    payload={'answer':'Aster 2.9.0 adds lazy imports [M1]. Calypso 7.1.2 adds parallel indexing [M2].',
             'anchors':[{'label':'M1','quote':'Lazy imports reduce startup time.'},
                        {'label':'M2','quote':'Parallel indexing reduces build time.'}]}
    anchors,reason=grounding.checked_review(payload,rows)
    assert reason is None
    assert any(a['label']=='M1' and '2.9.0' in a['quote'] for a in anchors)
    assert any(a['label']=='M2' and '7.1.2' in a['quote'] for a in anchors)
    assert grounding.valid_review({'answer':payload['answer'],'anchors':anchors},rows)


def test_version_completion_never_cross_cites_or_mints_missing_version():
    rows=[mcp('M1','Aster 2.9.0. New lazy imports.'),mcp('M2','Calypso 7.1.2. Parallel indexing.')]
    anchors=[{'label':'M1','quote':'New lazy imports.'},{'label':'M2','quote':'Parallel indexing.'}]
    for text in ('Aster 7.1.2 adds lazy imports [M1]. Calypso adds indexing [M2].',
                 'Aster 9.8.7 adds lazy imports [M1]. Calypso adds indexing [M2].'):
        assert grounding.checked_review({'answer':text,'anchors':anchors},rows)[1] is not None


def test_version_completion_cannot_use_truncated_or_url_only_evidence():
    rows=[mcp('M1','New lazy imports. URL: https://example.com/7.8.9/release')]
    payload={'answer':'The release is 7.8.9 [M1].','anchors':[{'label':'M1','quote':'New lazy imports.'}]}
    assert not grounding.valid_review(payload,rows)
    full=[mcp('M1','New lazy imports. '+'x '*20000+'Actual version 7.8.9.')]
    _,packet=grounding.review_request('Find version','',full,{},5000,return_packet=True)
    supplied=grounding.prepared_evidence_sources(packet)
    assert grounding.valid_review(payload,full)
    assert not grounding.checked_review(payload,supplied,prepared=True)[0]


def test_version_diagnostics_emit_only_numeric_identifiers_and_cited_labels():
    rows=grounding.source_views([mcp('M1','Aster 2.9.0. Sensitive source text.'),
          mcp('M2','Calypso 7.1.2.')])
    payload={'answer':'Aster 2.9.0 [M1], unknown 9.8.7. https://secret.example/1.2.3','anchors':[]}
    result=grounding.version_diagnostics(payload,rows)
    assert result==[{'version':'2.9.0','cited_source_labels':['M1']},
                    {'version':'9.8.7','cited_source_labels':[]}]
    assert 'Sensitive' not in json.dumps(result)
    assert 'secret.example' not in json.dumps(result)


def test_postfix_or_standalone_citation_cannot_borrow_another_subjects_version():
    rows=[mcp('M1','Aster 2.9.0. Lazy imports.'),mcp('M2','Calypso 7.1.2. Parallel indexing.')]
    anchors=[{'label':'M1','quote':'Lazy imports.'},{'label':'M2','quote':'Parallel indexing.'}]
    for wrong in ('Aster latest: version 7.1.2. [M1]\nCalypso adds indexing [M2].',
                  'Aster 7.1.2 adds lazy imports.\n[M1]\nCalypso adds indexing [M2].'):
        assert not grounding.valid_review({'answer':wrong,'anchors':anchors},rows)
    good='Aster 2.9.0 adds lazy imports. [M1]\nCalypso 7.1.2 adds indexing.\n[M2]'
    assert grounding.valid_review({'answer':good,'anchors':anchors},rows)


def test_same_version_in_two_subjects_requires_each_claims_own_anchor():
    rows=[mcp('M1','Aster 2.9.0. Lazy imports.'),mcp('M2','Calypso 2.9.0. Parallel indexing.')]
    payload={'answer':'Aster 2.9.0 adds lazy imports [M1]. Calypso 2.9.0 adds parallel indexing [M2].',
             'anchors':[{'label':'M1','quote':'Aster 2.9.0.'},{'label':'M2','quote':'Parallel indexing.'}]}
    anchors,reason=grounding.checked_review(payload,rows)
    assert reason is None
    assert any(a['label']=='M2' and '2.9.0' in a['quote'] for a in anchors)


def test_two_component_latest_versions_recognized_in_natural_language():
    rows=[mcp('M1','Calypso 19.0 is the latest stable release. Parallel indexing.')]
    anchors=[{'label':'M1','quote':'Parallel indexing.'}]
    for text in ('Calypso **19.0** is the latest stable release [M1].',
                 'The latest stable release is Calypso 19.0 [M1].',
                 'The latest stable version of Calypso is 19.0 [M1].'):
        result,reason=grounding.checked_review({'answer':text,'anchors':anchors},rows)
        assert reason is None and any('19.0' in a['quote'] for a in result)
        assert not grounding.valid_review({'answer':text.replace('19.0','99.0'),'anchors':anchors},rows)
    assert grounding.versions('Average latency is 2.5 seconds.')==set()


def test_two_component_old_version_does_not_become_latest_via_anchor_completion():
    rows=[mcp('M1','Latest stable Calypso release 19.0. Older release 18.0. Parallel indexing.')]
    payload={'answer':'Calypso 18.0 is the latest stable release [M1].',
             'anchors':[{'label':'M1','quote':'Parallel indexing.'}]}
    assert not grounding.valid_review(payload,rows)


def test_series_level_reference_does_not_conflict_with_separately_evidenced_patch():
    rows=[mcp('M1','Latest series 3.15. Aster 3.15.3 maintenance release.')]
    payload={'answer':'The latest stable release is Aster 3.15.3 [M1].',
             'anchors':[{'label':'M1','quote':'Aster 3.15.3 maintenance release.'}]}
    assert grounding.valid_review(payload,rows)
