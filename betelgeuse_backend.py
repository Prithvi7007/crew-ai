"""Opt-in Betelgeuse transport. No automatic provider fallback or model loading."""
import json
import os
from urllib.parse import urlsplit

ALIAS = 'qwen4:latest'
MAX_CONTEXT = 262144


def enabled():
    provider = os.getenv('CREW_INFERENCE_PROVIDER', 'ollama').strip().lower()
    if provider not in {'ollama', 'betelgeuse'}:
        raise ValueError('Invalid CREW_INFERENCE_PROVIDER')
    return provider == 'betelgeuse'


def url():
    value = os.getenv('BETELGEUSE_URL', 'http://127.0.0.1:18080').rstrip('/')
    parsed = urlsplit(value)
    if (parsed.scheme != 'http' or parsed.hostname not in {'127.0.0.1', '::1', 'localhost'}
            or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment):
        raise ValueError('Betelgeuse must use a private loopback HTTP endpoint')
    return value


async def model_id(client):
    response = await client.get(url() + '/v1/models')
    response.raise_for_status()
    data = response.json()['data']
    if not isinstance(data, list) or len(data) != 1:
        raise ValueError('Expected one resident Betelgeuse model')
    identifier = data[0]['id']
    expected = os.getenv('BETELGEUSE_MODEL_FILENAME', 'Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf')
    if not isinstance(identifier, str) or identifier.replace('\\', '/').rsplit('/', 1)[-1] != expected:
        raise ValueError('Unexpected Betelgeuse model')
    return identifier


async def models(client):
    await model_id(client)
    # Preserve the existing model identifier used in saved projects and tasks.
    # Never send the upstream Windows filesystem path to the browser.
    return [{'name': ALIAS, 'size': None}]


async def context(client):
    response = await client.get(url() + '/props')
    response.raise_for_status()
    value = response.json()['default_generation_settings']['n_ctx']
    if type(value) is not int or value < 2048:
        raise ValueError('Invalid Betelgeuse runtime context')
    return value


def convert_messages(messages):
    """Translate existing tool history without losing call identity.

    The gateway records tool results in dispatch order with tool_name.
    Reject inconsistent histories rather than guessing which tool ran.
    """
    # Normalize the gateway's separate policy, project instructions and
    # memory sections for chat templates expecting one leading system
    # message. Never collapse conversational turns or move tool results.
    converted = []
    pending = []
    for message in messages:
        role = message['role']
        item = {'role': role, 'content': message.get('content', '')}
        if role == 'tool':
            if not pending:
                raise ValueError('Tool result has no matching call')
            call = pending.pop(0)
            if message.get('tool_name') != call['function']['name']:
                raise ValueError('Tool result does not match pending call')
            item['tool_call_id'] = call['id']
        else:
            if pending:
                raise ValueError('Tool call is missing its result')
            if message.get('tool_calls'):
                if role != 'assistant':
                    raise ValueError('Invalid tool-call history')
                for original in message['tool_calls']:
                    function = original['function']
                    args = function['arguments']
                    identifier = original.get('id')
                    if not isinstance(identifier, str) or not identifier:
                        raise ValueError('Tool call has no provider ID; start a new run')
                    pending.append({'id': identifier, 'type': 'function', 'function': {
                        'name': function['name'],
                        'arguments': args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)}})
                item['tool_calls'] = list(pending)
        if role == 'system' and len(converted) == 1 and converted[0]['role'] == 'system':
            converted[0]['content'] += '\n\n' + item['content']
        else:
            converted.append(item)
    if pending:
        raise ValueError('Tool call is missing its result')
    return converted


async def payload(client, req, messages, *, tools=None, output_tokens=None, format_schema=None, think=None):
    if req.model != ALIAS:
        raise ValueError('Model not available on Betelgeuse')
    identifier = await model_id(client)
    runtime = await context(client)
    budget = output_tokens if output_tokens is not None else req.output_tokens
    if req.context > runtime or req.context > MAX_CONTEXT or budget >= req.context:
        raise ValueError('Requested context/output exceeds Betelgeuse runtime budget')
    result = {'model': identifier, 'messages': convert_messages(messages),
              'stream': True, 'max_tokens': budget,
              'stream_options': {'include_usage': True},
              'chat_template_kwargs': {'enable_thinking': req.think if think is None else think}}
    if tools:
        result['tools'] = tools
    if format_schema is not None:
        result['response_format'] = {'type': 'json_schema', 'schema': format_schema}
    return result


def metrics(usage, timings):
    result = {}
    for target, key, alternate in [('eval_count', 'predicted_n', 'completion_tokens'),
                                   ('prompt_eval_count', 'prompt_n', 'prompt_tokens')]:
        # Usage includes cached prompt tokens; timing prompt_n may not.
        value = usage.get(alternate, timings.get(key))
        if type(value) is int and value >= 0:
            result[target] = value
    value = timings.get('predicted_ms')
    if type(value) in (int, float) and value >= 0:
        result['eval_duration'] = round(value * 1_000_000)
    return result


async def events(response):
    """Translate SSE chunks into the gateway's internal event shape.

    Only emit completion after an explicit terminal marker and validated
    complete tool arguments. A disconnect must never dispatch a tool.
    """
    calls = {}
    finish = None
    usage, timings = {}, {}
    async for line in response.aiter_lines():
        if not line or line.startswith(':') or line.startswith('event:'):
            continue
        if not line.startswith('data:'):
            raise ValueError('Invalid Betelgeuse SSE event')
        body = line[5:].strip()
        if body == '[DONE]':
            if finish not in {'stop', 'length', 'tool_calls'}:
                raise ValueError('Missing or invalid Betelgeuse finish reason')
            if calls and finish == 'length':
                raise ValueError('Truncated tool call')
            completed = []
            ids = set()
            for index in sorted(calls):
                call = calls[index]
                args = json.loads(call['function']['arguments'])
                if (not isinstance(args, dict) or not call['id'] or not call['function']['name']
                        or call['id'] in ids):
                    raise ValueError('Invalid Betelgeuse tool call')
                ids.add(call['id'])
                call['function']['arguments'] = args
                completed.append(call)
            if finish == 'tool_calls' and not completed:
                raise ValueError('Missing Betelgeuse tool call')
            if completed and finish != 'tool_calls':
                raise ValueError('Unexpected tool-call finish reason')
            yield {'done': True, 'done_reason': finish, 'message': {'tool_calls': completed},
                   **metrics(usage, timings)}
            return
        data = json.loads(body)
        if not isinstance(data, dict):
            raise ValueError('Invalid Betelgeuse response')
        if data.get('error'):
            yield {'error': 'Betelgeuse stream error'}
            return
        if isinstance(data.get('usage'), dict):
            usage.update(data['usage'])
        if isinstance(data.get('timings'), dict):
            timings.update(data['timings'])
        choices = data.get('choices', [])
        if not choices:
            continue
        if len(choices) != 1 or choices[0].get('index', 0) != 0 or finish is not None:
            raise ValueError('Unexpected Betelgeuse choice')
        choice = choices[0]
        delta = choice.get('delta') or {}
        content = delta.get('content') or ''
        reasoning = delta.get('reasoning_content') or delta.get('reasoning') or ''
        fragments = delta.get('tool_calls') or []
        for fragment in fragments:
            index = fragment['index']
            if type(index) is not int or not 0 <= index < 64:
                raise ValueError('Invalid tool call index')
            call = calls.setdefault(index, {'id': '', 'type': 'function',
                                           'function': {'name': '', 'arguments': ''}})
            if fragment.get('id'):
                if call['id'] and call['id'] != fragment['id']:
                    raise ValueError('Conflicting tool call ID')
                call['id'] = fragment['id']
            if fragment.get('type', 'function') != 'function':
                raise ValueError('Unsupported tool type')
            function = fragment.get('function') or {}
            call['function']['name'] += function.get('name') or ''
            call['function']['arguments'] += function.get('arguments') or ''
        if choice.get('finish_reason') is not None:
            finish = choice['finish_reason']
        # Fragment activity resets the watchdog without dispatching unfinished calls.
        yield {'message': {'content': content, 'thinking': reasoning},
               'tool_activity': bool(fragments)}
