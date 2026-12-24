"""Model-only recovery cannot invoke MCP and retains the selected thinking mode."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import model_backend as backend


@pytest.mark.parametrize('thinking',[False,True])
def test_planning_recovers_transient_failure_then_grows_only_on_verified_exhaustion(monkeypatch,thinking):
    replies=AsyncMock(side_effect=[
        backend.ModelFailure('ReadError','receiving model output',1),
        backend.ModelFailure('StructuredOutputBudgetExhausted','model reasoning',2,recoverable=False),
        ({'goals':['actual']},{'eval_count':3})])
    monkeypatch.setattr(backend,'complete_json',replies)
    messages=[{'role':'user','content':'Review the resource'}]
    schema={'type':'object'}
    request=SimpleNamespace(model='actual')
    failures=[]
    result=asyncio.run(backend.planning_json('fixture',request,messages,schema,256,think=thinking,
        max_output_tokens=700,on_failure=lambda error,budget,retry:failures.append((error.kind,budget,retry))))
    assert result==({'goals':['actual']},{'eval_count':3})
    assert failures==[('ReadError',256,256),('StructuredOutputBudgetExhausted',256,512)]
    assert [c.args[4] for c in replies.await_args_list]==[256,256,512]
    assert all(c.args[:4]==('fixture',request,messages,schema) and c.kwargs['think'] is thinking for c in replies.await_args_list)


@pytest.mark.parametrize('kind,recoverable,ceiling,expected',[
    ('InvalidModelEvent',False,900,[256]),
    ('ReadError',True,900,[256,256]),
    ('NoVisibleOutput',False,900,[256,256]),
    ('StructuredOutputBudgetExhausted',False,700,[256,512,700]),
    ('StructuredOutputBudgetExhausted',False,256,[256]),
])
def test_persistent_failure_has_no_unbounded_replay(monkeypatch,kind,recoverable,ceiling,expected):
    error=backend.ModelFailure(kind,'model reasoning',1,recoverable=recoverable)
    replies=AsyncMock(side_effect=error)
    monkeypatch.setattr(backend,'complete_json',replies)
    diagnostics=[]
    with pytest.raises(backend.ModelFailure) as caught:
        asyncio.run(backend.planning_json('fixture',object(),[],{},256,think=True,
            max_output_tokens=ceiling,on_failure=lambda error,budget,retry:diagnostics.append((error.kind,budget,retry))))
    assert caught.value is error
    assert [c.args[4] for c in replies.await_args_list]==expected
    assert diagnostics[-1]==(kind,expected[-1],None)


@pytest.mark.parametrize('visible,expected',[('{"goals":[]}',True),('{"goals":',False)])
def test_structured_length_stop_distinguishes_valid_json_from_exhaustion(monkeypatch,visible,expected):
    async def stream(*args,**kwargs):
        yield {'type':'model_result','text':visible,'tool_calls':[],'metrics':{},'done_reason':'length'}
    monkeypatch.setattr(backend,'stream_turn',stream)
    if expected:
        assert asyncio.run(backend.complete_json('fixture',object(),[],{},256))==({'goals':[]},{})
    else:
        with pytest.raises(backend.ModelFailure,match='StructuredOutputBudgetExhausted'):
            asyncio.run(backend.complete_json('fixture',object(),[],{},256))
