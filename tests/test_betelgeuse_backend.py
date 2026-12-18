import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

import betelgeuse_backend as bel
import model_backend

REAL_CLIENT = httpx.AsyncClient

MODEL = r'C:\Users\example\Betelgeuse\models\UD-IQ4_XS\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf'
REQ = SimpleNamespace(model='qwen4:latest', context=262144, output_tokens=8192, think=True)


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv('CREW_INFERENCE_PROVIDER', 'betelgeuse')
    monkeypatch.setenv('BETELGEUSE_URL', 'http://127.0.0.1:18080')
    monkeypatch.delenv('BETELGEUSE_MODEL_FILENAME', raising=False)


def chunk(delta=None, finish=None, **extra):
    return {'choices': [{'index': 0, 'delta': delta or {}, 'finish_reason': finish}], **extra}


def transport(monkeypatch, events, *, runtime=262144, model=MODEL, done=True):
    requests = []
    real = REAL_CLIENT

    def handler(request):
        requests.append(request)
        assert request.url.host == '127.0.0.1'
        if request.url.path == '/v1/models':
            return httpx.Response(200, json={'data': [{'id': model}]})
        if request.url.path == '/props':
            return httpx.Response(200, json={'default_generation_settings': {'n_ctx': runtime}})
        assert request.url.path == '/v1/chat/completions'
        data = ': ping\n\n' + ''.join('data: '+json.dumps(event)+'\n\n' for event in events)
        if done:
            data += 'data: [DONE]\n\n'
        return httpx.Response(200, text=data, headers={'Content-Type': 'text/event-stream'})

    def client(**kwargs):
        assert kwargs.get('trust_env') is False
        return real(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(httpx, 'AsyncClient', client)
    return requests


def run(req=REQ, messages=None, **kwargs):
    async def collect():
        return [x async for x in model_backend.stream_turn(
            'http://ollama', req, messages or [{'role': 'user', 'content': 'hi'}], **kwargs)]
    return asyncio.run(collect())


def test_stream_maps_reasoning_usage_and_timing(monkeypatch, enabled):
    requests = transport(monkeypatch, [
        chunk({'role': 'assistant', 'reasoning_content': 'private reasoning'}),
        chunk({'content': 'hello '}),
        chunk({'content': 'world'}, 'stop', timings={'predicted_ms': 250.0, 'predicted_n': 5}),
        {'choices': [], 'usage': {'completion_tokens': 5, 'prompt_tokens': 10}},
    ])
    result = run()
    assert [x['type'] for x in result] == ['delta', 'delta', 'model_result']
    assert result[-1]['text'] == 'hello world'
    assert result[-1]['metrics']['eval_count'] == 5
    assert result[-1]['metrics']['prompt_eval_count'] == 10
    assert result[-1]['metrics']['eval_duration'] == 250000000
    assert result[-1]['done_reason'] == 'stop'
    body = json.loads(requests[-1].content)
    assert body['model'] == MODEL and body['max_tokens'] == 8192
    assert body['chat_template_kwargs'] == {'enable_thinking': True}
    assert 'options' not in body and 'keep_alive' not in body


def test_complete_tool_fragments_and_preserve_id(monkeypatch, enabled):
    requests = transport(monkeypatch, [
        chunk({'tool_calls': [{'index': 0, 'id': 'call_A', 'type': 'function',
                               'function': {'name': 'run_python', 'arguments': '{"code":'}}]}),
        chunk({'tool_calls': [{'index': 0, 'function': {'arguments': '"print(1)"'}}]}),
        chunk({'tool_calls': [{'index': 0, 'function': {'arguments': '}'}}]}, 'tool_calls'),
    ])
    tools = [{'type': 'function', 'function': {'name': 'run_python', 'parameters': {'type': 'object'}}}]
    result = run(tools=tools)
    assert len(result) == 1
    calls = result[-1]['tool_calls']
    assert calls == [{'id': 'call_A', 'type': 'function',
                      'function': {'name': 'run_python', 'arguments': {'code': 'print(1)'}}}]
    assert json.loads(requests[-1].content)['tools'] == tools
    messages = bel.convert_messages([
        {'role': 'assistant', 'content': '', 'tool_calls': calls},
        {'role': 'tool', 'tool_name': 'run_python', 'content': '1'},
    ])
    assert messages[1]['tool_call_id'] == 'call_A'
    assert json.loads(messages[0]['tool_calls'][0]['function']['arguments']) == {'code': 'print(1)'}


@pytest.mark.parametrize('events,done', [
    ([chunk({'content': 'unfinished'})], False),
    ([chunk({'content': 'unfinished'}, 'stop')], False),
    ([chunk({'tool_calls': [{'index': 0, 'id': 'call_X', 'function': {'name': 'run_python', 'arguments': '{'}}]}, 'tool_calls')], True),
    ([chunk({'tool_calls': [{'index': 0, 'id': 'call_X', 'function': {'name': 'run_python', 'arguments': '{}'}}]}, 'length')], True),
])
def test_invalid_or_interrupted_stream_never_completes(monkeypatch, enabled, events, done):
    transport(monkeypatch, events, done=done)
    with pytest.raises(model_backend.ModelFailure):
        run()


def test_context_and_model_identity_fail_closed(monkeypatch, enabled):
    requests = transport(monkeypatch, [], runtime=125184)
    with pytest.raises(model_backend.ModelFailure):
        run()
    assert all(r.method == 'GET' for r in requests)
    requests = transport(monkeypatch, [], model='unexpected.gguf')
    with pytest.raises(model_backend.ModelFailure):
        run()
    assert all(r.method == 'GET' for r in requests)


def test_model_discovery_does_not_expose_desktop_path(monkeypatch, enabled):
    transport(monkeypatch, [])
    async def discover():
        async with httpx.AsyncClient(trust_env=False) as client:
            return await bel.models(client)
    assert asyncio.run(discover()) == [{'name': 'qwen4:latest', 'size': None}]


def test_loopback_only(monkeypatch, enabled):
    monkeypatch.setenv('BETELGEUSE_URL', 'http://example.com:18080')
    with pytest.raises(ValueError):
        bel.url()


def test_structured_output_uses_schema(monkeypatch, enabled):
    requests = transport(monkeypatch, [chunk({'content': '{"fact":"yes"}'}, 'stop')])
    schema = {'type': 'object', 'properties': {'fact': {'type': 'string'}}}
    result = run(format_schema=schema, think=False, output_tokens=128)
    body = json.loads(requests[-1].content)
    assert result[-1]['text'] == '{"fact":"yes"}'
    assert body['response_format'] == {'type': 'json_schema', 'schema': schema}
    assert body['max_tokens'] == 128
    assert body['chat_template_kwargs']['enable_thinking'] is False

def test_gateway_planned_reads_roundtrip_through_real_transport(monkeypatch, enabled):
    import repository_tasks
    args={'operation':'directory','repository':'owner/crew-ai','path':''}
    first=repository_tasks.planned_call('fixture-run',1,args)
    second=repository_tasks.planned_call('fixture-run',2,{**args,'operation':'file','path':'app.py'})
    messages=[{'role':'user','content':'Review the repo'}]
    for call in (first,second):
        messages.extend([{'role':'assistant','content':'','tool_calls':[call]},
                         {'role':'tool','tool_name':'github_read','content':'verified evidence'}])
    requests=transport(monkeypatch,[chunk({'content':'Verified'},'stop')])
    assert run(messages=messages)[-1]['text']=='Verified'
    sent=json.loads(requests[-1].content)['messages']
    assert sent[1]['tool_calls'][0]['id']==sent[2]['tool_call_id']==first['id']
    assert sent[3]['tool_calls'][0]['id']==sent[4]['tool_call_id']==second['id']
    assert first['id']!=second['id']
    # Missing provider IDs still fail closed, rather than being fabricated
    # by the adapter. Only the gateway planner creates its own IDs.
    messages[1]['tool_calls'][0].pop('id')
    with pytest.raises(ValueError,match='no provider ID'):
        bel.convert_messages(messages)


def test_full_capacity_auto_allocation_reaches_real_adapter(monkeypatch,enabled):
    import generation_budget
    monkeypatch.setattr(generation_budget,'MAX_CONTEXT',262144)
    monkeypatch.delenv('CREW_AUTO_CONTEXT_MAX',raising=False)
    query=SimpleNamespace(content='hello',python=False,web_search=False,file_ids=[])
    plan={'instructions':'','enabled':[],'plugins':[]}
    allocation=generation_budget.allocate(query,plan,history_bytes=0,model_limit=262144)
    request=SimpleNamespace(model='qwen4:latest',think=False,context=allocation['context'],output_tokens=allocation['output_tokens'])
    requests=transport(monkeypatch,[chunk({'content':'ok'},'stop')],runtime=262144)
    assert run(req=request)[-1]['text']=='ok'
    assert request.context==262144
    assert json.loads(requests[-1].content)['max_tokens']==131072
