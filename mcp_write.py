"""Explicit, one-shot writes. Never registered as model-callable tools.

Only operator-reviewed, project-bound write relays are eligible. A provider
acknowledgement is not independent verification of an external mutation.
"""
from contextlib import closing
from dataclasses import dataclass, field
import asyncio
import hashlib
import json
import os
import re
import secrets
import time

from fastapi import Depends, HTTPException, Request

import mcp_connections
import mcp_registry
import mcp_transport
import plugin_registry
import workspace_store

CATALOG_ENV = 'CREW_MCP_WRITE_CATALOG_JSON'
TTL = 600
MAX_ARGS = 32768
KEY = re.compile(r'[a-z][a-z0-9_-]{0,63}')
HEX = re.compile(r'[0-9a-f]{64}')
TOKEN_ENV = re.compile(r'CREW_MCP_WRITE_[A-Z0-9_]{1,64}_TOKEN')


class Denied(ValueError):
    pass


@dataclass(frozen=True)
class Grant:
    key: str
    project_id: str
    endpoint: str
    relay_policy: str
    tool_name: str
    description: str
    parameters: dict
    fixed_arguments: dict
    revision: str
    token: str = field(repr=False)
    direct_id: str | None = None


def grants():
    """No user, model, or remote endpoint can contribute write policies."""
    import mcp_direct
    direct=mcp_direct.write_grants()
    raw = os.getenv(CATALOG_ENV, '')
    if not raw:
        return direct
    try:
        if len(raw.encode()) > 65536:
            raise ValueError()
        catalog = mcp_transport.strict_json(raw)
        if not isinstance(catalog, dict) or set(catalog) != {'grants'} or not isinstance(catalog['grants'], list) or len(catalog['grants']) > 32:
            raise ValueError()
        # A write relay must not share a configured read relay address or token reference.
        read = [s for group in mcp_registry.catalogs() for s in group.values()]
        out, seen = {}, set()
        for g in catalog['grants']:
            if not isinstance(g, dict) or set(g) != {
                'key', 'project_id', 'endpoint', 'token_env', 'relay_policy',
                'tool_name', 'description', 'input_schema', 'fixed_arguments',
            }:
                raise ValueError()
            key, project, endpoint, token_ref, policy, tool, desc, schema, fixed = (
                g[k] for k in ('key', 'project_id', 'endpoint', 'token_env', 'relay_policy',
                               'tool_name', 'description', 'input_schema', 'fixed_arguments'))
            if not isinstance(key, str) or not KEY.fullmatch(key) or key in seen:
                raise ValueError()
            seen.add(key)
            if not isinstance(project, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', project):
                raise ValueError()
            match = mcp_registry.ENDPOINT.fullmatch(endpoint) if isinstance(endpoint, str) else None
            if not match or not 1024 <= int(match.group(1)) <= 65535:
                raise ValueError()
            if not isinstance(token_ref, str) or not TOKEN_ENV.fullmatch(token_ref):
                raise ValueError()
            if any(s.endpoint == endpoint or s.token_env == token_ref for s in read):
                raise ValueError()
            if not isinstance(policy, str) or not HEX.fullmatch(policy):
                raise ValueError()
            if not isinstance(tool, str) or not mcp_registry.TOOL_NAME.fullmatch(tool):
                raise ValueError()
            if not isinstance(desc, str) or not desc.strip() or len(desc) > 512:
                raise ValueError()
            if not isinstance(schema, dict) or schema.get('additionalProperties') is not False or len(mcp_registry.canonical(schema)) > 8192:
                raise ValueError()
            plugin_registry.validate_schema(schema)
            if not isinstance(fixed, dict) or not fixed:
                raise ValueError()
            # Every configured scope anchor must be a required argument.
            if not set(fixed) <= set(schema.get('required', [])):
                raise ValueError()
            partial = {**schema, 'required': list(fixed)}
            plugin_registry.validate_arguments(partial, fixed)
            token = os.getenv(token_ref, '')
            # Missing or rotated credentials cannot authorize any old proposal.
            if not mcp_connections.valid_token(token) or len(token) < 32:
                continue
            if token in desc or any(isinstance(v, str) and token in v for v in fixed.values()) or any(token == os.getenv(s.token_env, '') for s in read):
                raise ValueError()
            # Store only the grant revision, not the credential or its standalone hash.
            revision = hashlib.sha256(mcp_registry.canonical(g) + b'\x00' + token.encode()).hexdigest()
            out[key] = Grant(key, project, endpoint, policy, tool, desc, schema, fixed, revision, token)
        if set(out)&set(direct):raise ValueError()
        return {**out,**direct}
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        raise Denied('Write catalog unavailable') from None


def authorized(project, key):
    grant = grants().get(key)
    if not grant or grant.project_id != project:
        raise Denied('Write grant is not available in this project')
    return grant


def validate(grant, args):
    try:
        import mcp_direct
        bridge=grant.direct_id and grant.endpoint==mcp_direct.LOCAL
        if bridge:mcp_direct.validate_bridge_arguments(grant.parameters,args)
        else:plugin_registry.validate_arguments(grant.parameters,args)
        payload = mcp_registry.canonical(args)
        def contains_token(value):
            if isinstance(value,str):return bool(grant.token and grant.token in value)
            if isinstance(value,list):return any(contains_token(v) for v in value)
            if isinstance(value,dict):return any(contains_token(k) or contains_token(v) for k,v in value.items())
            return False
        if len(payload) > (mcp_direct.BRIDGE_MAX_ARGS if bridge else MAX_ARGS) or contains_token(args):
            raise ValueError()
        if any(mcp_registry.canonical(args[k]) != mcp_registry.canonical(v)
               for k, v in grant.fixed_arguments.items()):
            raise ValueError()
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        raise Denied('Write arguments do not match the reviewed schema and project scope') from None


async def rpc(grant, method, params):
    if grant.direct_id:
        import mcp_direct
        try:
            record=mcp_direct.load(grant.direct_id)
            if not record or authorized(grant.project_id,grant.key)!=grant:raise mcp_direct.Unavailable('Write review changed')
            result=await mcp_direct.request(record,method,params,expected=grant.relay_policy if method=='tools/call' else None)
            # Standard MCP tool results may omit isError (meaning false).
            if method=='tools/call' and 'isError' not in result:result={**result,'isError':False}
            return result
        except mcp_direct.Unavailable:raise mcp_transport.McpTransportError('Direct MCP write request unavailable') from None
    return await mcp_transport.rpc(grant.endpoint, grant.token, method, params, relay_policy=grant.relay_policy)


async def discover(grant):
    """Fresh authenticated discovery. No calls on mismatched or ambiguous contracts."""
    if grant.direct_id:
        import mcp_direct
        try:await mcp_direct.check_write(grant)
        except mcp_direct.Unavailable:raise Denied('Direct MCP write review changed or discovery failed') from None
        return
    cursor, seen = None, {}
    try:
        for _ in range(4):
            page = await rpc(grant, 'tools/list', {} if cursor is None else {'cursor': cursor})
            tools = page.get('tools')
            if not isinstance(tools, list) or len(tools) + len(seen) > 128:
                raise ValueError()
            for tool in tools:
                if not isinstance(tool, dict) or not isinstance(tool.get('name'), str) or tool['name'] in seen:
                    raise ValueError()
                seen[tool['name']] = tool
            cursor = page.get('nextCursor')
            if cursor is None:
                break
            if not isinstance(cursor, str) or not cursor or len(cursor) > 512:
                raise ValueError()
        else:
            raise ValueError()
        target = seen[grant.tool_name]
        if target.get('annotations', {}).get('readOnlyHint') is not False:
            raise ValueError()
        if mcp_registry.canonical(target.get('inputSchema')) != mcp_registry.canonical(grant.parameters):
            raise ValueError()
        if authorized(grant.project_id, grant.key) != grant:
            raise ValueError()
    except (mcp_transport.McpTransportError, ValueError, TypeError, KeyError, AttributeError,
            OverflowError, RecursionError):
        raise Denied('Write relay discovery failed or reviewed policy changed') from None


def schema(c):
    # Retain receipts even if the project is removed. New calls always require a live project.
    c.execute("""CREATE TABLE IF NOT EXISTS mcp_write_proposals (
        id TEXT PRIMARY KEY, project_id TEXT NOT NULL, grant_key TEXT NOT NULL,
        revision TEXT NOT NULL, tool_name TEXT NOT NULL, description TEXT NOT NULL,
        arguments TEXT NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL,
        created REAL NOT NULL, expires REAL NOT NULL, updated REAL NOT NULL,
        result_digest TEXT)""")
    if 'result_text' not in {r[1] for r in c.execute('PRAGMA table_info(mcp_write_proposals)')}:
        c.execute('ALTER TABLE mcp_write_proposals ADD COLUMN result_text TEXT')
    columns={r[1] for r in c.execute('PRAGMA table_info(mcp_write_proposals)')}
    for column in ('run_id','operation_id','reconciliation_text','reconciliation_outcome'):
        if column not in columns:c.execute('ALTER TABLE mcp_write_proposals ADD COLUMN '+column+' TEXT')
    c.execute('CREATE UNIQUE INDEX IF NOT EXISTS mcp_proposal_run_operation ON mcp_write_proposals(run_id,operation_id) WHERE run_id IS NOT NULL')


def run_receipts(c,project,run_id):
    return [{**view(row),'revision':row['revision']} for row in c.execute('SELECT * FROM mcp_write_proposals WHERE project_id=? AND run_id=? ORDER BY created,id',(project,run_id))]


def run_ready(c,project,run_id):
    rows=run_receipts(c,project,run_id)
    return bool(rows) and all(r['state'] not in ('pending','dispatching_or_unknown') for r in rows)


def reject_run(c,project,run_id):
    c.execute("UPDATE mcp_write_proposals SET state='rejected',updated=? WHERE project_id=? AND run_id=? AND state='pending'",(time.time(),project,run_id))


def record_digest(row):
    return mcp_registry.digest({
        'version': 1, 'id': row['id'], 'project_id': row['project_id'],
        'grant_key': row['grant_key'], 'revision': row['revision'],
        'tool_name': row['tool_name'], 'arguments': json.loads(row['arguments']),
        'expires': row['expires'],
    })


def get(c, project, identifier):
    row = c.execute('SELECT * FROM mcp_write_proposals WHERE project_id=? AND id=?',
                    (project, identifier)).fetchone()
    if row is None:
        raise HTTPException(404, 'Write proposal not found')
    return row


def view(row):
    state = row['state']
    if state == 'pending' and row['expires'] <= time.time():
        state = 'expired'
    # A process interruption after claiming is never eligible for retry.
    if state == 'dispatching':
        state = 'dispatching_or_unknown'
    return {'id': row['id'], 'project_id': row['project_id'], 'grant_key': row['grant_key'],
            'tool_name': row['tool_name'], 'description': row['description'],
            'arguments': json.loads(row['arguments']), 'digest': row['digest'],
            'state': state, 'created': row['created'], 'expires': row['expires'],
            'updated': row['updated'], 'result_digest': row['result_digest'],
            **({'result_text':dict(row)['result_text']} if dict(row).get('result_text') is not None else {}),
            **({'reconciliation_text':dict(row)['reconciliation_text'],'reconciliation_outcome':dict(row)['reconciliation_outcome']} if dict(row).get('reconciliation_text') is not None else {})}


def prepared(c, project, identifier, digest):
    row = get(c, project, identifier)
    if row['state'] != 'pending' or row['expires'] <= time.time():
        raise HTTPException(409, 'Proposal is expired, used or unavailable; never retry an unresolved write')
    if not secrets.compare_digest(row['digest'], digest) or not secrets.compare_digest(row['digest'], record_digest(row)):
        raise HTTPException(409, 'Exact operation digest does not match')
    if c.execute("SELECT 1 FROM mcp_write_proposals WHERE project_id=? AND grant_key=? AND id<>? AND state IN ('unknown','dispatching')",
                 (project,row['grant_key'],identifier)).fetchone():
        raise HTTPException(409, 'Unresolved operation on this grant; reconcile before proceeding')
    if dict(row).get('run_id'):
        run=c.execute('SELECT state FROM analysis_runs WHERE project_id=? AND id=?',(project,row['run_id'])).fetchone()
        if run is None or run['state'] not in ('running','awaiting_approval'):
            raise HTTPException(409,'Associated run is not awaiting approval')
    grant = authorized(project, row['grant_key'])
    if grant.revision != row['revision'] or grant.tool_name != row['tool_name']:
        raise Denied('Write grant changed; review a new proposal')
    args = json.loads(row['arguments'])
    validate(grant, args)
    return grant, args


async def read_body(request, keys, *, max_bytes=65536):
    try:
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > max_bytes:
                raise ValueError()
            data.extend(chunk)
        obj = mcp_transport.strict_json(data)
        if not isinstance(obj, dict) or set(obj) != keys:
            raise ValueError()
        return obj
    except (ValueError, TypeError, UnicodeError, OverflowError, RecursionError):
        raise HTTPException(422, 'Invalid write approval request') from None


PROPOSAL_PREFIX = 'write-proposal:'

def proposal_snapshot(project_id):
    """Nonsecret exact operator-granted proposal descriptors; never executable writes."""
    try:
        return [{'key': PROPOSAL_PREFIX+g.key, 'grant_key':g.key, 'digest':g.revision,
                 'name':g.tool_name, 'description':g.description, 'parameters':g.parameters,
                 'fixed_arguments':g.fixed_arguments}
                for g in grants().values() if g.project_id==project_id]
    except Denied:
        return []

def proposal_alias(descriptor):
    return 'propose_write_'+hashlib.sha256(descriptor['key'].encode()).hexdigest()[:24]

# Explicit literal mode is a user-to-server binding, never a model-to-server
# substitution. The reviewed relay still receives its original argument schema.
EXACT_MARKER = re.compile(r'\bexact JSON arguments\b', re.I)
EXACT_REFERENCE = 'current_user_exact_arguments'
REFERENCE_SCHEMA = {'type':'object','properties':{'arguments_ref':{
    'type':'string','enum':[EXACT_REFERENCE],
    'description':'Use the exact current user supplied JSON object without transcribing it.'}},
    'required':['arguments_ref'],'additionalProperties':False}


def exact_request_parts(text):
    """Recognize an explicitly labelled terminal JSON object, not history or tool output."""
    marker = EXACT_MARKER.search(text)
    if marker is None:
        return None
    start = text.find('{', marker.end())
    return (text, None) if start < 0 else (text[:start], text[start:])


def bind_exact_proposal(project_id, prefix, payload, descriptors):
    """Freeze one named and currently granted proposal with user-authored values only."""
    aliases = re.findall(r'(?<![a-zA-Z0-9_])propose_write_[a-f0-9]{24}(?![a-zA-Z0-9_])', prefix)
    names = set(aliases)
    matches = [d for d in descriptors if proposal_alias(d) in names]
    if len(names) != 1 or len(matches) != 1:
        raise Denied('Exact JSON arguments require one named authorized proposal tool in this project')
    try:
        if payload is None or len(payload.encode('utf-8')) > 1024*1024*6:
            raise ValueError()
        args = mcp_transport.strict_json(payload)
        d = matches[0]
        grant = authorized(project_id, d['grant_key'])
        if grant.revision != d['digest']:
            raise ValueError()
        validate(grant, args)
    except (ValueError, TypeError, UnicodeError, OverflowError, RecursionError):
        raise Denied('Exact JSON arguments must be one valid terminal object matching the reviewed schema and scope') from None
    return [{**d, 'exact_arguments':args}]


def proposal_model_schema(descriptor):
    return REFERENCE_SCHEMA if 'exact_arguments' in descriptor else descriptor['parameters']


def proposal_model_arguments(descriptor, args):
    """Resolve only the exact opted-in reference; refuse model-provided replacements."""
    if 'exact_arguments' in descriptor:
        plugin_registry.validate_arguments(REFERENCE_SCHEMA, args)
        args = descriptor['exact_arguments']
    if descriptor['grant_key'].startswith('direct-'):
        import mcp_direct
        mcp_direct.validate_bridge_arguments(descriptor['parameters'],args)
    else:plugin_registry.validate_arguments(descriptor['parameters'],args)
    return args


async def create_proposal(db, pid, key, arguments, *, expected_revision=None, run_id=None, operation_id=None):
    """Only discovery and durable pending recording. Never calls tools/call."""
    with closing(db()) as c:
        workspace_store.project(c, pid)
    grant = authorized(pid, key)
    if expected_revision is not None and grant.revision != expected_revision:
        raise Denied('Write grant changed; prepare a new turn')
    validate(grant, arguments)
    await discover(grant)
    now = time.time()
    row = {'id': secrets.token_hex(24), 'project_id': pid, 'grant_key': grant.key,
           'revision': grant.revision, 'tool_name': grant.tool_name, 'description': grant.description,
           'arguments': mcp_registry.canonical(arguments).decode(), 'state': 'pending',
           'created': now, 'expires': now + TTL, 'updated': now, 'result_digest': None, 'run_id':run_id, 'operation_id':operation_id}
    row['digest'] = record_digest(row)
    with closing(db()) as c, c:
        c.execute('BEGIN IMMEDIATE')
        workspace_store.project(c, pid)
        if run_id:
            run=c.execute('SELECT state FROM analysis_runs WHERE id=? AND project_id=?',(run_id,pid)).fetchone()
            if not run or run['state']!='running' or not operation_id:raise Denied('Run is not active')
            existing=c.execute('SELECT * FROM mcp_write_proposals WHERE project_id=? AND run_id=? AND operation_id=?',(pid,run_id,operation_id)).fetchone()
            if existing:
                if existing['grant_key']!=grant.key or existing['revision']!=grant.revision or existing['arguments']!=row['arguments']:
                    raise Denied('Recorded proposal arguments changed')
                return view(existing)
        if c.execute("""SELECT 1 FROM mcp_write_proposals WHERE project_id=? AND grant_key=?
            AND (state IN ('unknown','dispatching') OR (arguments=? AND state='pending' AND expires>?))""",
            (pid, grant.key, row['arguments'], now)).fetchone():
            raise HTTPException(409, 'Matching write is pending or unresolved; reconcile before proceeding')
        if authorized(pid, grant.key) != grant:
            raise Denied('Write grant changed')
        c.execute("""INSERT INTO mcp_write_proposals
            (id,project_id,grant_key,revision,tool_name,description,arguments,digest,state,created,expires,updated,result_digest,run_id,operation_id)
            VALUES (:id,:project_id,:grant_key,:revision,:tool_name,:description,:arguments,:digest,:state,:created,:expires,:updated,:result_digest,:run_id,:operation_id)""", row)
        return view(row)


def install(app, gateway):
    protected = [Depends(gateway['auth'])]

    def same_origin(request):
        origin = gateway['ORIGIN'] or str(request.base_url).rstrip('/')
        if not origin or request.headers.get('origin') != origin:
            raise HTTPException(403, 'Write proposals and approvals require same-origin access')

    def project(c, pid):
        if not pid:
            raise HTTPException(422, 'An explicit project is required')
        return workspace_store.project(c, pid)['id']

    @app.get('/api/mcp/write/grants', dependencies=protected)
    async def list_grants(project_id: str):
        with closing(gateway['db']()) as c:
            pid = project(c, project_id)
        try:
            return [{'key': g.key, 'tool_name': g.tool_name, 'description': g.description,
                     'parameters': g.parameters, 'fixed_arguments': g.fixed_arguments}
                    for g in grants().values() if g.project_id == pid]
        except Denied as exc:
            raise HTTPException(503, str(exc)) from None

    @app.post('/api/mcp/write/proposals', dependencies=protected)
    async def propose(request: Request, project_id: str):
        same_origin(request)
        body = await read_body(request, {'grant_key', 'arguments'}, max_bytes=1024*1024+4096)
        if not isinstance(body['grant_key'], str):
            raise HTTPException(422, 'Invalid grant key')
        with closing(gateway['db']()) as c:
            pid = project(c, project_id)
        try:
            return await create_proposal(gateway['db'], pid, body['grant_key'], body['arguments'])
        except Denied as exc:
            raise HTTPException(403, str(exc)) from None

    @app.get('/api/mcp/write/proposals', dependencies=protected)
    async def list_proposals(project_id: str):
        with closing(gateway['db']()) as c:
            pid = project(c, project_id)
            return [view(row) for row in c.execute(
                "SELECT * FROM mcp_write_proposals WHERE project_id=? ORDER BY created DESC LIMIT 50", (pid,))]

    @app.get('/api/mcp/write/proposals/{identifier}', dependencies=protected)
    async def receipt(identifier: str, project_id: str):
        with closing(gateway['db']()) as c:
            return view(get(c, project(c, project_id), identifier))

    @app.post('/api/mcp/write/proposals/{identifier}/reject', dependencies=protected)
    async def reject(identifier: str, request: Request, project_id: str):
        same_origin(request)
        body=await read_body(request,{'digest'})
        with closing(gateway['db']()) as c,c:
            c.execute('BEGIN IMMEDIATE')
            pid=project(c,project_id);row=get(c,pid,identifier)
            if not isinstance(body['digest'],str) or not secrets.compare_digest(row['digest'],body['digest']):
                raise HTTPException(409,'Exact operation digest does not match')
            if row['state']!='pending':raise HTTPException(409,'Proposal is no longer pending')
            c.execute("UPDATE mcp_write_proposals SET state='rejected',updated=? WHERE project_id=? AND id=? AND state='pending'",(time.time(),pid,identifier))
            return view(get(c,pid,identifier))

    @app.post('/api/mcp/write/proposals/{identifier}/reconcile', dependencies=protected)
    async def reconcile(identifier: str, request: Request, project_id: str):
        # Local receipt settlement only. No provider call, implicit grant, or
        # reuse of approval. An interrupted/dispatching write is not settleable.
        same_origin(request)
        body=await read_body(request,{'digest','outcome','verification'},max_bytes=8192)
        digest=body['digest'];outcome=body['outcome'];verification=body['verification']
        if not isinstance(digest,str) or not HEX.fullmatch(digest):
            raise HTTPException(422,'Exact SHA-256 digest required')
        if outcome not in ('applied','not_applied') or not isinstance(verification,str) or not 10<=len(verification.strip())<=2000:
            raise HTTPException(422,'Record an independently verified outcome and evidence')
        with closing(gateway['db']()) as c,c:
            c.execute('BEGIN IMMEDIATE')
            pid=project(c,project_id);row=get(c,pid,identifier)
            if not secrets.compare_digest(row['digest'],digest) or not secrets.compare_digest(record_digest(row),digest):
                raise HTTPException(409,'Exact operation digest does not match')
            if row['state']!='unknown':raise HTTPException(409,'Only a completed unknown receipt can be reconciled')
            if dict(row).get('run_id'):
                run=c.execute('SELECT state FROM analysis_runs WHERE id=? AND project_id=?',(row['run_id'],pid)).fetchone()
                if run is not None and run['state'] in ('queued','running','awaiting_approval'):
                    raise HTTPException(409,'Wait for the linked run to stop before reconciliation')
            changed=c.execute("""UPDATE mcp_write_proposals SET state='reconciled',reconciliation_outcome=?,reconciliation_text=?,updated=?
                WHERE id=? AND project_id=? AND state='unknown' AND digest=?""",
                (outcome,verification.strip(),time.time(),identifier,pid,digest)).rowcount
            if changed!=1:raise HTTPException(409,'Receipt changed; review again')
            return view(get(c,pid,identifier))

    @app.post('/api/mcp/write/proposals/{identifier}/approve', dependencies=protected)
    async def approve(identifier: str, request: Request, project_id: str):
        same_origin(request)
        body = await read_body(request, {'digest'})
        digest = body['digest']
        if not isinstance(digest, str) or not HEX.fullmatch(digest):
            raise HTTPException(422, 'Exact SHA-256 digest required')
        try:
            with closing(gateway['db']()) as c:
                pid = project(c, project_id)
                grant, args = prepared(c, pid, identifier, digest)
            await discover(grant)
            with closing(gateway['db']()) as c, c:
                # Atomic claim across process/worker boundaries, before any mutation.
                c.execute('BEGIN IMMEDIATE')
                project(c, pid)
                latest, checked = prepared(c, pid, identifier, digest)
                row=get(c,pid,identifier)
                if latest != grant or checked != args:
                    raise Denied('Write policy or proposal changed')
                changed = c.execute("""UPDATE mcp_write_proposals SET state='dispatching',updated=?
                    WHERE id=? AND project_id=? AND state='pending' AND digest=? AND expires>?""",
                    (time.time(), identifier, pid, digest, time.time())).rowcount
                if changed != 1:
                    raise HTTPException(409, 'Proposal is already claimed or expired')
        except Denied as exc:
            raise HTTPException(403, str(exc)) from None

        state, result_digest, result_text = 'unknown', None, None
        try:
            result = await rpc(grant, 'tools/call', {'name': grant.tool_name, 'arguments': args})
            # Even a provider-declared error might follow a mutation. Never assume
            # it did not happen; never retry. Only explicit valid acknowledgements count.
            content = result.get('content')
            if isinstance(content, list) and content and all(
                isinstance(p, dict) and p.get('type') == 'text' and isinstance(p.get('text'), str)
                and p['text'].strip() for p in content
            ):
                if result.get('isError') is False:
                    result_digest = mcp_registry.digest(result)
                    state = 'acknowledged'
                # Bounded approved direct-connector response for linked runs; retain existing legacy Bridge behavior.
                import mcp_direct
                if dict(row).get('run_id') or (grant.direct_id and grant.endpoint==mcp_direct.LOCAL):
                    text='\n'.join(p['text'] for p in content)
                    if grant.token:text=text.replace(grant.token,'[REDACTED]')
                    data=text.encode()
                    result_text=text if len(data)<=32768 else data[:32768].decode('utf-8','ignore')+' [truncated]'
        except (mcp_transport.McpTransportError, ValueError, TypeError, AttributeError, KeyError,
                OverflowError, RecursionError):
            pass
        except asyncio.CancelledError:
            raise
        finally:
            # Only bounded, explicitly approved private Bridge results enter receipts.
            with closing(gateway['db']()) as c, c:
                c.execute("""UPDATE mcp_write_proposals SET state=?,result_digest=?,result_text=?,updated=?
                    WHERE id=? AND project_id=? AND state='dispatching'""",
                    (state, result_digest, result_text, time.time(), identifier, pid))
        with closing(gateway['db']()) as c:
            return view(get(c, pid, identifier))
