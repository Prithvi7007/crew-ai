"""Privacy-preserving evidence for real model requests in live acceptance only."""
import contextvars
import json


def _catalog_contract(payload):
    """Recognize a complete-request proposal or review bound to the offered catalog."""
    try:
        response_format = payload['response_format']
        if response_format['type'] != 'json_schema':
            return False
        schema = response_format['schema']
        fields = schema['properties']
        if set(fields) != {'objectives', 'answer_requirements', 'scope'} or set(schema['required']) != set(fields):
            return False
        row = fields['objectives']['items']
        required = {'id', 'source', 'goal', 'alias', 'arguments', 'depends_on'}
        if set(row['required']) != required or set(row['properties']) != required:
            return False
        data = json.loads(payload['messages'][-1]['content'])
        if not isinstance(data['request'], str) or not data['request'].strip():
            return False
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
        return (set(row['properties']['alias']['enum']) == aliases | {''}
            and row['properties']['arguments']['type'] == ['object', 'null']
            and row['properties']['source']['type'] == 'string')

    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        return False


def _review_request(payload):
    """Recognize actual progressive reconciliation, never a draft rewrite."""
    try:
        data=json.loads(payload['messages'][-1]['content'])
        boundary=data['reconciliation_boundary']
        ledger=data['accepted_objectives']
        observed=data['observed_plan']
        receipts=data['current_receipts']
        return (boundary in ('effect','completion') and isinstance(ledger,list)
                and bool(ledger) and isinstance(observed,dict)
                and isinstance(observed.get('steps'),list) and isinstance(receipts,list)
                and (bool(receipts) if boundary=='completion' else isinstance(data['next_effect'],dict)))
    except (KeyError, TypeError, ValueError, IndexError):
        return False

def request_metadata(payload, model_filename):
    """Retain only booleans, never prompts, credentials, schemas or output."""
    model = payload.get('model')
    return {
        'model_verified': isinstance(model, str) and model.replace(chr(92), '/').rsplit('/', 1)[-1] == model_filename,
        'think': payload.get('chat_template_kwargs', {}).get('enable_thinking'),
        'native_tools': bool(payload.get('tools')),
        'reviewed_catalog_plan': _catalog_contract(payload),
        'plan_review': _catalog_contract(payload) and _review_request(payload),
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
    expected = {'model_verified', 'think', 'native_tools', 'reviewed_catalog_plan', 'plan_review'}
    if not all(set(row) == expected and all(type(v) is bool for v in row.values()) for row in rows):
        raise ValueError('Invalid live model evidence')
    matching = [row for row in rows if row['model_verified'] and row['think'] is thinking]
    if not matching:
        raise ValueError('No completed actual model request in the tested thinking mode')
    catalog = sum(row['reviewed_catalog_plan'] for row in matching)
    native = sum(row['native_tools'] for row in matching)
    reviews = sum(row['plan_review'] for row in matching)
    if require_catalog and (not reviews or catalog <= reviews):
        raise ValueError('No completed proposal and observation reconciliation bound to the reviewed catalog in the tested run')
    return {'thinking': thinking, 'completed_requests': len(matching),
            'reviewed_catalog_plans': catalog, 'plan_reviews': reviews, 'native_tool_requests': native}
