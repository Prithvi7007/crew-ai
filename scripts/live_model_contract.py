"""Privacy-preserving evidence for real model requests in live acceptance only."""
import contextvars
import json


def _catalog_contract(payload):
    """Recognize a keyed adaptive-plan schema bound to the offered catalog."""
    try:
        response_format = payload['response_format']
        if response_format['type'] != 'json_schema':
            return False
        schema = response_format['schema']
        steps = schema['properties']['steps']
        goals = steps['properties']
        if not goals or set(steps['required']) != set(goals):
            return False
        data = json.loads(payload['messages'][-1]['content'])
        catalog = data['reviewed_tools']
        if not isinstance(catalog, list) or not catalog:
            return False
        aliases = set()
        for tool in catalog:
            if (not isinstance(tool['alias'], str) or not tool['alias']
                    or not isinstance(tool['name'], str) or not tool['name']
                    or not isinstance(tool['server'], str) or not tool['server']
                    or not isinstance(tool['description'], str)
                    or not isinstance(tool['input_schema'], dict)
                    or tool['alias'] in aliases):
                return False
            aliases.add(tool['alias'])
        if set(data['independent_objectives']) != set(goals):
            return False
        return all(
            set(goal['properties']['alias']['enum']) == aliases | {''}
            and set(goal['required']) == {'alias', 'arguments', 'depends_on'}
            and goal['properties']['arguments']['type'] == ['object', 'null']
            for goal in goals.values()
        )
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        return False


def request_metadata(payload, model_filename):
    """Retain only booleans, never prompts, credentials, schemas or output."""
    model = payload.get('model')
    return {
        'model_verified': isinstance(model, str) and model.replace(chr(92), '/').rsplit('/', 1)[-1] == model_filename,
        'think': payload.get('chat_template_kwargs', {}).get('enable_thinking'),
        'native_tools': bool(payload.get('tools')),
        'reviewed_catalog_plan': _catalog_contract(payload),
    }


def install_observer(backend, trace, model_filename):
    """Observe actual payload and parsed terminal SSE event in the same task.

    A constructed payload or disconnected stream alone cannot satisfy the gate.
    The real transport and its validation remain unchanged.
    """
    pending = contextvars.ContextVar('live_acceptance_model_request', default=None)
    original_payload, original_events = backend.payload, backend.events

    async def payload(*args, **kwargs):
        value = await original_payload(*args, **kwargs)
        pending.set(request_metadata(value, model_filename))
        return value

    async def events(response):
        async for event in original_events(response):
            if event.get('done'):
                metadata = pending.get()
                if metadata is None:
                    raise ValueError('Acceptance model completion lacks request metadata')
                with trace.open('a') as out:
                    out.write(json.dumps(metadata, separators=(',', ':')) + '\n')
                pending.set(None)
            yield event

    backend.payload, backend.events = payload, events


def cursor(trace):
    return trace.stat().st_size if trace.exists() else 0


def evidence_since(trace, offset, thinking, *, require_catalog=False):
    """Require a real terminal completion that matches the tested mode."""
    if not trace.is_file():
        raise ValueError('Missing live model completion trace')
    with trace.open() as handle:
        handle.seek(offset)
        rows = [json.loads(line) for line in handle]
    expected = {'model_verified', 'think', 'native_tools', 'reviewed_catalog_plan'}
    if not all(set(row) == expected and all(type(v) is bool for v in row.values()) for row in rows):
        raise ValueError('Invalid live model evidence')
    matching = [row for row in rows if row['model_verified'] and row['think'] is thinking]
    if not matching:
        raise ValueError('No completed actual model request in the tested thinking mode')
    catalog = sum(row['reviewed_catalog_plan'] for row in matching)
    native = sum(row['native_tools'] for row in matching)
    if require_catalog and not catalog:
        raise ValueError('No completed structured plan bound to the reviewed catalog in the tested run')
    return {'thinking': thinking, 'completed_requests': len(matching),
            'reviewed_catalog_plans': catalog, 'native_tool_requests': native}
