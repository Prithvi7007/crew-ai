import pytest
from memory_grounding import ground_candidates

def test_grounding_is_exact_unicode_normalized_and_deduplicated():
    quote='東京で週次予測を使う';payload={'memories':[{'key':' STYLE ','quote':quote},{'key':'style','quote':'different'}]}
    assert ground_candidates(payload,quote)==[{'key':'style','quote':quote}]
    assert payload['memories'][0]['key']==' STYLE '

@pytest.mark.parametrize('payload',[None,[],{}, {'memories':None},{'memories':{}},{'memories':[None,1,{'key':1,'quote':'yes'},{'key':'a','quote':1},{'key':'','quote':'yes'},{'key':'a'*121,'quote':'yes'},{'key':'x','quote':'invented'},{'key':'x','quote':' '},{'key':'x','quote':'yes','extra':True}]}])
def test_malformed_and_hallucinated_candidates_are_rejected(payload):
    assert ground_candidates(payload,'yes')==[]

def test_no_memory_count_cap():
    assert len(ground_candidates({'memories':[{'key':str(i),'quote':'yes'} for i in range(250)]},'yes'))==250
