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


_MODE_ROLES = {'generation', 'answer_review', 'catalog_plan', 'maintenance', 'unclassified'}


def _mode_role(payload, *, maintenance_schemas, answer_review_schemas, catalog):
    """Classify only exact known schema roles; leave other structured calls unknown."""
    if 'response_format' not in payload:
        return 'generation'
    response_format = payload.get('response_format')
    if not isinstance(response_format, dict) or response_format.get('type') != 'json_schema':
        return 'unclassified'
    schema = response_format.get('schema')
    if isinstance(schema, dict):
        if any(schema == known for known in answer_review_schemas):
            return 'answer_review'
        if any(schema == known for known in maintenance_schemas):
            return 'maintenance'
    if catalog:
        return 'catalog_plan'
    return 'unclassified'


def install_observer(backend, trace, model_filename, *, track_modes=False,
                     maintenance_schemas=(), answer_review_schemas=()):
    """Observe actual payload and parsed terminal SSE event in the same task.

    A constructed payload or disconnected stream alone cannot satisfy the gate.
    The real transport and its validation remain unchanged.
    """
    pending = contextvars.ContextVar('live_acceptance_model_request', default=None)
    original_payload, original_events = backend.payload, backend.events

    async def payload(*args, **kwargs):
        value = await original_payload(*args, **kwargs)
        metadata = request_metadata(value, model_filename)
        if track_modes:
            metadata['mode_role'] = _mode_role(value,
                maintenance_schemas=maintenance_schemas,
                answer_review_schemas=answer_review_schemas,
                catalog=metadata['reviewed_catalog_plan'])
        pending.set(metadata)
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


def _read_rows(trace, offset):
    if not trace.is_file():
        raise ValueError('Missing live model completion trace')
    with trace.open() as handle:
        handle.seek(offset)
        rows = [json.loads(line) for line in handle]
    expected = {'model_verified', 'think', 'native_tools', 'reviewed_catalog_plan', 'plan_review'}
    for row in rows:
        if (not isinstance(row, dict) or set(row) not in (expected, expected | {'mode_role'})
                or not all(type(row[key]) is bool for key in expected)
                or ('mode_role' in row and (not isinstance(row['mode_role'],str) or row['mode_role'] not in _MODE_ROLES))):
            raise ValueError('Invalid live model evidence')
    return rows


def mode_audit_since(trace, offset, thinking):
    """Expose ALL observed terminal modes, preserving maintenance distinctions.

    Only the actual validated provider payload/completion proves mode. Unknown
    structured stages remain unknown; an opposite-mode call there prevents a
    new strict audit pass rather than silently treating it as maintenance.
    """
    rows = _read_rows(trace, offset)
    roles = {role: {'matching': 0, 'opposite': 0} for role in sorted(_MODE_ROLES)}
    actual = wrong = 0
    for row in rows:
        if not row['model_verified']:
            wrong += 1
            continue
        actual += 1
        role = row.get('mode_role', 'unclassified')
        roles[role]['matching' if row['think'] is thinking else 'opposite'] += 1
    answer_roles = ('generation', 'answer_review', 'catalog_plan')
    answer_matching = sum(roles[role]['matching'] for role in answer_roles)
    answer_opposite = sum(roles[role]['opposite'] for role in answer_roles)
    unknown_opposite = roles['unclassified']['opposite']
    extended = bool(rows) and all('mode_role' in row for row in rows)
    return {
        'extended_trace': extended, 'actual_completed_requests': actual,
        'wrong_model_completed_requests': wrong, 'roles': roles,
        'answer_affecting_mode_mismatches': answer_opposite,
        'unclassified_mode_mismatches': unknown_opposite,
        'model_verified': actual > 0 and wrong == 0,
        'mode_verified': bool(extended and actual > 0 and wrong == 0
                              and roles['generation']['matching'] > 0
                              and answer_matching and not answer_opposite and not unknown_opposite),
    }


def evidence_since(trace, offset, thinking, *, require_catalog=False):
    """Require a real terminal completion that matches the tested mode."""
    rows = _read_rows(trace, offset)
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
