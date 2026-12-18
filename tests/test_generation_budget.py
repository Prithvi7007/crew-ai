"""Regression tests for the bounded automatic generation policy."""
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

import generation_budget as budget
import tool_routing

PLAN={'instructions':'','enabled':['python','web','files'],'plugins':[]}


def req(content='Hello',**overrides):
    return SimpleNamespace(**(dict(content=content,python=False,web_search=False,
                                   file_ids=[],think=False)|overrides))


def allocate(r, history=0, limit=65536, cap=16384):
    return budget.allocate(r, PLAN, history_bytes=history, model_limit=limit,
                           configured_cap=cap)


def test_short_chat_uses_full_cap():
    g=allocate(req())
    assert g['context']==16384
    assert g['output_tokens']==8192
    assert g['context_mode']=='summary'


def test_tool_tasks_get_larger_budget():
    g=allocate(req('Create a PDF',python=True),history=6000)
    assert g['context']==16384
    assert g['output_tokens']==8192


def test_long_report_gets_full_output_budget():
    g=allocate(req('Write a comprehensive research report'))
    assert g['output_tokens']==8192
    assert g['context']>g['output_tokens']


def test_history_growth_and_verified_limits():
    small=allocate(req(),history=1000)
    big=allocate(req(),history=60000,limit=12288)
    assert small['context']==16384
    assert big['context']==12288
    assert big['output_tokens']<big['context']
    assert allocate(req(),history=60000,cap=8192)['context']==8192


def test_missing_metadata_uses_conservative_fallback():
    g=allocate(req('Create a PDF',python=True),limit=None)
    assert g['context']<=4096
    assert g['output_tokens']<g['context']
    assert not g['metadata_verified']


def test_invalid_or_small_context_limit():
    with pytest.raises(ValueError):
        allocate(req(),limit=1024)
    with pytest.raises(ValueError):
        allocate(req('x'*20000),limit=4096)


@pytest.mark.parametrize('limit',[262144,1048576])
def test_both_retained_models_use_maximum_context(limit):
    for query in ('Hi','Create a PDF','Write a comprehensive report'):
        g=allocate(req(query),limit=limit,cap=125000)
        assert g['context']==125000
        assert g['output_tokens']==62500
        assert g['policy']=='adaptive-capacity-v2'


class Chat(BaseModel):
    content:str
    context:int=4096
    output_tokens:int=1024
    context_mode:str='strict'
    python:bool=False
    web_search:bool=False
    file_ids:list[str]=[]


def test_effective_frozen_allocation_preserves_original():
    original=Chat(content='Create a PDF')
    g=allocate(req('Create a PDF',python=True))
    effective=tool_routing.effective(original,{'generation':g})
    assert effective.context==g['context']
    assert effective.output_tokens==g['output_tokens']
    assert effective.context_mode=='summary'
    assert original.context==4096
    assert original.output_tokens==1024
    assert original.context_mode=='strict'
    assert tool_routing.effective(original,{}) is original
