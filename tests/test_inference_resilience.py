"""Inference failure/recovery tests use synthetic streams, never desktop Ollama."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

import model_backend as backend


REQ=SimpleNamespace(model='fixture',context=125000,output_tokens=16384,think=False)
MESSAGES=[{'role':'user','content':'Synthetic prompt, not logged'}]


class Body(httpx.AsyncByteStream):
    def __init__(self,events):self.events=events;self.closed=False
    async def __aiter__(self):
        for delay,event in self.events:
            await asyncio.sleep(delay)
            if isinstance(event,Exception):raise event
            yield (json.dumps(event)+'\n').encode() if event is not None else b'\n'
    async def aclose(self):self.closed=True


def transport(monkeypatch,handler):
    real=httpx.AsyncClient
    monkeypatch.setattr(backend.httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(handler),**kw))


async def collect(**kw):
    return [item async for item in backend.stream_turn('http://fixture',REQ,MESSAGES,**kw)]


def test_defaults_and_explicit_bounds(monkeypatch):
    monkeypatch.delenv('CREW_MODEL_IDLE_SECONDS',raising=False)
    monkeypatch.delenv('CREW_MODEL_TOTAL_SECONDS',raising=False)
    assert backend.limits()==(1200,3600)
    monkeypatch.setenv('CREW_MODEL_IDLE_SECONDS','900')
    assert backend.limits()==(900,3600)
    monkeypatch.setenv('CREW_MODEL_TOTAL_SECONDS','100')
    with pytest.raises(ValueError):backend.limits()


def test_reasoning_counts_as_progress_without_exposing_content(monkeypatch):
    monkeypatch.setattr(backend,'limits',lambda:(.15,2))
    body=Body([(.08,{'message':{'thinking':'PRIVATE REASONING'}}),
               (.08,{'message':{'content':'Answer'}}),(.08,{'done':True,'eval_count':4})])
    def handler(req):
        p=json.loads(req.content)
        assert p['options']=={'num_ctx':125000,'num_predict':16384}
        return httpx.Response(200,stream=body)
    transport(monkeypatch,handler)
    progress=[]
    result=asyncio.run(collect(on_progress=progress.append))
    assert result[-1]['text']=='Answer' and body.closed
    assert any(p['thinking_chars']>0 for p in progress)
    assert 'PRIVATE REASONING' not in json.dumps(progress)


def test_blank_keepalives_do_not_reset_inactivity_watchdog(monkeypatch):
    monkeypatch.setattr(backend,'limits',lambda:(.06,2))
    calls=[]
    body=Body([(.02,None)]*10)
    def handler(req):
        calls.append(req);return httpx.Response(200,stream=body)
    transport(monkeypatch,handler)
    with pytest.raises(backend.ModelFailure) as result:asyncio.run(collect())
    assert result.value.kind=='ModelInactivityTimeout'
    assert result.value.stage=='awaiting model output'
    assert len(calls)==1 and body.closed


def test_connect_failure_retries_once_without_changing_payload(monkeypatch):
    calls=[]
    def handler(req):
        calls.append(req.content)
        if len(calls)==1:raise httpx.ConnectError('PRIVATE connection detail')
        return httpx.Response(200,stream=Body([(0,{'message':{'content':'OK'}}),(0,{'done':True})]))
    transport(monkeypatch,handler)
    progress=[]
    result=asyncio.run(collect(on_progress=progress.append))
    assert result[-1]['text']=='OK' and len(calls)==2 and calls[0]==calls[1]
    assert any(p['state']=='retrying connection' for p in progress)


def test_status_error_is_classified_and_not_replayed(monkeypatch,caplog):
    calls=[]
    def handler(req):
        calls.append(req);return httpx.Response(500,json={'error':'PRIVATE server body'})
    transport(monkeypatch,handler)
    with pytest.raises(backend.ModelFailure) as result:asyncio.run(collect())
    assert result.value.kind=='HTTPStatusError' and result.value.status==500
    assert result.value.recoverable and len(calls)==1
    assert 'PRIVATE' not in str(result.value) and 'PRIVATE' not in caplog.text


def test_partial_stream_transport_error_is_not_replayed(monkeypatch):
    calls=[]
    body=Body([(0,{'message':{'content':'partial'}}),(0,httpx.ReadError('PRIVATE detail'))])
    def handler(req):
        calls.append(req);return httpx.Response(200,stream=body)
    transport(monkeypatch,handler)
    seen=[]
    async def run():
        async for item in backend.stream_turn('http://fixture',REQ,MESSAGES):seen.append(item)
    with pytest.raises(backend.ModelFailure) as result:asyncio.run(run())
    assert result.value.kind=='ReadError' and result.value.stage=='receiving model output'
    assert seen==[{'type':'delta','content':'partial'}] and len(calls)==1 and body.closed


def test_cancellation_closes_stream_and_never_retries(monkeypatch):
    calls=[]
    body=Body([(0,{'message':{'content':'partial'}}),(60,{'done':True})])
    def handler(req):
        calls.append(req);return httpx.Response(200,stream=body)
    transport(monkeypatch,handler)
    async def run():
        first=asyncio.Event()
        async def consumer():
            async for item in backend.stream_turn('http://fixture',REQ,MESSAGES,on_progress=lambda _:None):
                first.set()
        task=asyncio.create_task(consumer())
        await asyncio.wait_for(first.wait(),1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):await task
    asyncio.run(run())
    assert len(calls)==1 and body.closed
