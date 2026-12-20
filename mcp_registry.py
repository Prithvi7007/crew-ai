"""Operator-owned read-only MCP grants and authenticated discovery.

No endpoint comes from a project, tool schema, model response, or tool result.
Only explicitly configured, authenticated loopback servers are supported.
Remote annotations/descriptions are untrusted. A discovered schema must exactly
match the operator-pinned schema before a versioned per-tool grant is offered.
"""
import asyncio
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import os
import re
import secrets
import time

import plugin_registry
import mcp_transport
import mcp_connections

VERSION = 1
TTL = 300
MAX_SERVERS = 4
MAX_TOOLS = 16
MAX_OUTPUT_BYTES = 16384
SERVER_ID = re.compile(r'[a-z][a-z0-9_-]{0,31}')
TOOL_NAME = re.compile(r'[A-Za-z0-9_.-]{1,80}')
ENDPOINT = re.compile(r'http://127\.0\.0\.1:([1-9][0-9]{3,4})/mcp')
TOKEN_VAR = re.compile(r'CREW_MCP_[A-Z0-9_]{1,64}_TOKEN')


class McpUnavailable(ValueError):
    pass


@dataclass(frozen=True)
class Server:
    id: str
    endpoint: str
    token_env: str
    tools: tuple
    epoch: str | None = None
    catalog_digest: str | None = None
    relay_policy: str | None = None
    direct: bool = False


def canonical(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def is_grant(key):
    return isinstance(key,str) and key.startswith('mcp:')


def alias(tool):
    return 'mcp_'+tool['server_id'].replace('-','_')+'_'+tool['digest'][:20]


def parse_config(raw):
    """Validate exact operator-owned endpoints, descriptions and flat schemas."""
    if not raw:
        return {}
    try:
        if len(raw.encode())>65536:raise ValueError()
        data=mcp_transport.strict_json(raw)
        if not isinstance(data,dict) or set(data)!={'servers'}:raise ValueError()
        servers=data['servers']
        if not isinstance(servers,list) or len(servers)>MAX_SERVERS:raise ValueError()
        result={};count=0
        for item in servers:
            if not isinstance(item,dict) or set(item)-{'id','endpoint','token_env','tools','relay_policy'} or not {'id','endpoint','token_env','tools'}<=set(item):raise ValueError()
            sid,endpoint,token_env,tools=(item[k] for k in ('id','endpoint','token_env','tools'))
            policy=item.get('relay_policy')
            if 'relay_policy' in item and (not isinstance(policy,str) or not re.fullmatch(r'[0-9a-f]{64}',policy)):raise ValueError()
            if not isinstance(sid,str) or not SERVER_ID.fullmatch(sid) or sid in result:raise ValueError()
            m=ENDPOINT.fullmatch(endpoint) if isinstance(endpoint,str) else None
            if not m or not 1024<=int(m.group(1))<=65535:raise ValueError()
            if not isinstance(token_env,str) or not TOKEN_VAR.fullmatch(token_env):raise ValueError()
            if not isinstance(tools,list) or not tools:raise ValueError()
            approved=[];seen=set()
            for t in tools:
                if not isinstance(t,dict) or set(t)!={'name','description','input_schema','read_only'}:raise ValueError()
                name,desc,schema=t['name'],t['description'],t['input_schema']
                if not isinstance(name,str) or not TOOL_NAME.fullmatch(name) or name in seen:raise ValueError()
                if t['read_only'] is not True or not isinstance(desc,str) or not desc.strip() or len(desc)>512:raise ValueError()
                if not isinstance(schema,dict) or schema.get('additionalProperties') is not False:raise ValueError()
                if len(canonical(schema))>8192:raise ValueError()
                plugin_registry.validate_schema(schema)
                if len(schema['properties'])>12:raise ValueError()
                count+=1
                if count>MAX_TOOLS:raise ValueError()
                seen.add(name)
                fingerprint=digest({'server':sid,'endpoint':endpoint,'credential_ref':token_env,'tool':t,'contract':VERSION,**({'relay_policy':policy} if policy else {})})
                approved.append({'key':f'mcp:{sid}:{name}:{fingerprint[:20]}','digest':fingerprint,
                    'id':name,'name':f'{sid}: {name}','version':fingerprint[:12],'runtime':'mcp_read',
                    'server_id':sid,'tool_name':name,'description':desc,'parameters':deepcopy(schema),
                    'access':'Operator-allowlisted read-only MCP tool; arguments sent to configured connector',
                    'installed':True})
            result[sid]=Server(sid,endpoint,token_env,tuple(approved),relay_policy=policy)
        if len({alias(t) for s in result.values() for t in s.tools})!=count:raise ValueError()
        return result
    except (ValueError,TypeError,KeyError,OverflowError,RecursionError):
        raise McpUnavailable('Invalid server-owned MCP configuration') from None


def _product_catalog(servers):
    import mcp_direct
    # parse_config also validates the separate external development adapter's
    # own config; only the product catalog may use the filtered result.
    return {sid:s for sid,s in servers.items()
            if s.endpoint!=mcp_direct.LOCAL
            and sid not in ('crew-dev-bridge','development-bridge','crew-development-bridge')
            and not any(mcp_direct.bridge_tool(t['tool_name']) for t in s.tools)}

def catalogs():
    legacy=_product_catalog(parse_config(os.getenv('CREW_MCP_REGISTRY_JSON','')))
    managed=_product_catalog(parse_config(os.getenv('CREW_MCP_MANAGER_CATALOG_JSON','')))
    if (set(legacy)&set(managed) or len(legacy)+len(managed)>MAX_SERVERS
            or sum(len(s.tools) for s in (*legacy.values(),*managed.values()))>MAX_TOOLS):
        raise McpUnavailable('Duplicate MCP IDs or combined catalog resource limit')
    return legacy,managed


def catalog_hash(server):
    return digest({'id':server.id,'endpoint':server.endpoint,'credential_ref':server.token_env,
                   'tool_digests':[t['digest'] for t in server.tools]})


def bound(server,epoch,policy):
    tools=[]
    for original in server.tools:
        tool=deepcopy(original)
        fingerprint=digest({'pinned_tool':tool['digest'],'connection_epoch':epoch})
        tool.update(key=f"mcp:{server.id}:{tool['tool_name']}:{fingerprint[:20]}",
                    digest=fingerprint,version=fingerprint[:12])
        tools.append(tool)
    return Server(server.id,server.endpoint,server.token_env,tuple(tools),epoch,policy,server.relay_policy)


def config():
    """Legacy configuration and currently connected managed routes only."""
    legacy,managed=catalogs()
    for sid,server in managed.items():
        try:record=mcp_connections.load(sid)
        except mcp_connections.ConnectionError:continue  # Deny this connector, preserve other approved routes.
        policy=catalog_hash(server)
        if record and record['catalog_digest']==policy:
            legacy[sid]=bound(server,record['epoch'],policy)
    import mcp_direct
    direct=mcp_direct.servers()
    # Legacy operator-owned IDs retain priority; direct connectors are separate.
    legacy.update({k:v for k,v in direct.items() if k not in legacy and k not in managed})
    return legacy


def connections():
    _,managed=catalogs()
    result=[]
    try:
        for sid,server in managed.items():
            record=mcp_connections.load(sid)
            connected=bool(record and record['catalog_digest']==catalog_hash(server))
            result.append({'id':sid,'approved_tools':len(server.tools),'connected':connected,
                           'needs_reconnect':bool(record and not connected)})
    except mcp_connections.ConnectionError:
        raise McpUnavailable('MCP credential storage unavailable') from None
    return result


def managed_server(server_id):
    return catalogs()[1].get(server_id)


_MANAGER_LOCK=asyncio.Lock()


async def connect(server_id,token):
    if not mcp_connections.valid_token(token):raise McpUnavailable('Invalid MCP credential')
    async with _MANAGER_LOCK:
        server=managed_server(server_id)
        if server is None:raise McpUnavailable('MCP connection is not operator approved')
        policy=catalog_hash(server)
        epoch=secrets.token_hex(32)
        candidate=bound(server,epoch,policy)
        # Test only authenticated discovery; never execute a tool during setup.
        try:
            approved=await _discover(candidate,token)
            if not approved:raise McpUnavailable('No discovered tools match the reviewed catalog')
            if managed_server(server_id)!=server:raise McpUnavailable('MCP catalog changed during connection')
            mcp_connections.save(server_id,{'token':token,'catalog_digest':policy,'epoch':epoch})
        except (mcp_transport.McpTransportError,mcp_connections.ConnectionError,ValueError,TypeError,KeyError,OverflowError,RecursionError):
            raise McpUnavailable('MCP connection failed; check credential and pinned schemas') from None
        _CACHE[server_id]=(time.monotonic()+TTL,tuple(approved),candidate)
        return {'id':server_id,'connected':True,'tools':deepcopy(approved)}


async def disconnect(server_id):
    async with _MANAGER_LOCK:
        if managed_server(server_id) is None:raise McpUnavailable('MCP connection is not operator approved')
        try:mcp_connections.remove(server_id)
        except mcp_connections.ConnectionError:raise McpUnavailable('MCP credential storage unavailable') from None
        _CACHE.pop(server_id,None)
        return {'id':server_id,'connected':False}


# Per-process cache contains only operator-approved, discovered descriptors.
_CACHE: dict[str,tuple[float,tuple,Server]] = {}


def servers():
    configured=config()
    return [{'id':s.id,'approved_tools':len(s.tools)} for s in configured.values()]


def snapshot(enabled=None,*,project_id=None):
    try: configured=config()
    except McpUnavailable:return []
    selected=None if enabled is None else set(enabled)
    result=[]
    for sid,server in configured.items():
        try:credential(server)
        except McpUnavailable:continue
        cached=_CACHE.get(sid)
        if not cached or cached[0]<=time.monotonic() or cached[2]!=server:continue
        current={p['key']:p for p in server.tools}
        for descriptor in cached[1]:
            if (current.get(descriptor['key'])==descriptor and (selected is None or descriptor['key'] in selected)
                    and (project_id is None or not server.direct or descriptor.get('project_id')==project_id)):
                result.append(deepcopy(descriptor))
    return result


def credential(server):
    if server.direct:
        import mcp_direct
        try:record=mcp_direct.load(server.id)
        except mcp_direct.Unavailable:raise McpUnavailable('MCP connector unavailable') from None
        if not record or record['epoch']!=server.epoch or record['endpoint']!=server.endpoint:raise McpUnavailable('MCP connector changed')
        return record['token']
    if server.epoch is not None:
        try:record=mcp_connections.load(server.id)
        except mcp_connections.ConnectionError:raise McpUnavailable('MCP credential storage unavailable') from None
        if not record or (record['epoch'],record['catalog_digest'])!=(server.epoch,server.catalog_digest):
            raise McpUnavailable('MCP managed connection changed or disconnected')
        token=record['token']
    else:token=os.getenv(server.token_env,'')
    if not mcp_connections.valid_token(token):
        raise McpUnavailable('MCP server credential unavailable')
    return token


async def _server_rpc(server,token,method,params):
    if server.direct:
        import mcp_direct
        try:
            record=mcp_direct.load(server.id)
            if not record or record['epoch']!=server.epoch or record['token']!=token:raise mcp_direct.Unavailable('MCP connector changed')
            expected=None
            if method=='tools/call':
                name=params['name']
                t=next((t for t,v in mcp_direct.reviewed(record,'read') if t['name']==name),None)
                if not t:raise mcp_direct.Unavailable('Read tool approval revoked')
                expected=t['fingerprint']
            return await mcp_direct.request(record,method,params,expected=expected)
        except mcp_direct.Unavailable:raise mcp_transport.McpTransportError('Direct MCP request unavailable') from None
    kwargs={'relay_policy':server.relay_policy} if server.relay_policy else {}
    return await mcp_transport.rpc(server.endpoint,token,method,params,**kwargs)


async def _discover(server,token,*,rpc=None):
    rpc=rpc or _server_rpc
    seen={};cursor=None
    for _ in range(4):
        page=await rpc(server,token,'tools/list',{} if cursor is None else {'cursor':cursor})
        tools=page.get('tools')
        if not isinstance(tools,list) or len(tools)+len(seen)>128:raise McpUnavailable('Invalid MCP discovery response')
        for remote in tools:
            if not isinstance(remote,dict) or not isinstance(remote.get('name'),str) or remote['name'] in seen:
                raise McpUnavailable('Invalid MCP discovery response')
            seen[remote['name']]=remote
        cursor=page.get('nextCursor')
        if cursor is None:break
        if not isinstance(cursor,str) or not cursor or len(cursor)>512:raise McpUnavailable('Invalid MCP discovery cursor')
    else:raise McpUnavailable('MCP discovery exceeded page limit')
    approved=[]
    for local in server.tools:
        remote=seen.get(local['tool_name'])
        if not remote:continue
        annotations=remote.get('annotations')
        if (not isinstance(annotations,dict) or annotations.get('readOnlyHint') is not True
                or annotations.get('destructiveHint') is True
                or ('destructiveHint' in annotations and type(annotations['destructiveHint']) is not bool)):continue
        if canonical(remote.get('inputSchema'))!=canonical(local['parameters']):continue
        approved.append(deepcopy(local))
    return approved


async def discover(server_id):
    configured=config()
    server=configured.get(server_id)
    if server is None:raise McpUnavailable('MCP server is not configured')
    try:
        if server.direct:
            import mcp_direct
            approved=await mcp_direct.discover_reads(server)
        else:approved=await _discover(server,credential(server))
        if config().get(server_id)!=server:raise McpUnavailable('MCP policy changed during discovery')
        _CACHE[server_id]=(time.monotonic()+TTL,tuple(approved),server)
        return deepcopy(approved)
    except (mcp_transport.McpTransportError,ValueError,TypeError,KeyError,OverflowError,RecursionError):
        cached=_CACHE.get(server_id)
        if cached and cached[2]==server:_CACHE.pop(server_id,None)
        raise McpUnavailable('Authenticated MCP discovery failed or schema policy changed') from None


def check_selection(enabled, previous=(), *, project_id=None):
    """A stale enabled key may be removed; it cannot be newly authorized."""
    available={t['key'] for t in snapshot(project_id=project_id)}
    if any(is_grant(k) and k not in available and k not in previous for k in enabled):
        raise McpUnavailable('Discover and review the current version of this MCP tool before enabling it')


def validated_arguments(tool,args,*,max_bytes=8192):
    plugin_registry.validate_arguments(tool['parameters'],args)
    if len(canonical(args))>max_bytes:
        raise ValueError('MCP arguments exceed resource policy')


async def refresh_granted(enabled):
    """Refresh expired/missing discovery only for already-approved project grants.

    Discovery performs no tools/call and never creates or expands grants.
    One failed connector must not hide healthy connectors.
    """
    selected={k for k in enabled if is_grant(k)}
    if not selected:return
    try:configured=config()
    except McpUnavailable:return
    ready={t['key'] for t in snapshot(selected)}
    async def refresh(server):
        try:await discover(server.id)
        except McpUnavailable:pass
    # A fresh but partial discovery may indicate genuine schema drift; do not
    # hammer the provider on every turn in that case.
    targets=[]
    for server in configured.values():
        if not any(t['key'] in selected and t['key'] not in ready for t in server.tools):continue
        cached=_CACHE.get(server.id)
        if cached and cached[0]>time.monotonic() and cached[2]==server:continue
        targets.append(server)
    await asyncio.gather(*(refresh(server) for server in targets))


def availability(enabled):
    """Sanitized project-scoped counts, not proof of a successful tool call."""
    selected={k for k in enabled if is_grant(k)}
    result={'granted':len(selected),'configured':0,'connected':0,'available':0,'state':'not_configured'}
    try:
        legacy,managed=catalogs()
        import mcp_direct
        result['configured']=len(legacy)+len(managed)+len(mcp_direct.records())
        result['available']=len(snapshot(selected))
        if not result['configured']:return result
        for server in config().values():
            try:credential(server)
            except McpUnavailable:continue
            result['connected']+=1
        if not result['connected']:result['state']='not_connected'
        elif not selected:result['state']='not_granted'
        elif result['available']==len(selected):result['state']='ready'
        elif result['available']:result['state']='partial'
        else:result['state']='unavailable'
    except McpUnavailable:result['state']='invalid_configuration'
    return result


async def prepare_call(frozen,args,*,project_id=None):
    """Authenticated fresh discovery before calling, then return pinned target."""
    validated_arguments(frozen,args)
    server=config().get(frozen['server_id'])
    if server is None or frozen not in server.tools or server.direct and (not project_id or frozen.get('project_id')!=project_id):raise McpUnavailable('MCP tool policy or project review was revoked or changed')
    discovered=await discover(server.id)
    if frozen not in discovered:raise McpUnavailable('MCP tool no longer matches the pinned read-only schema')
    return server


async def call(server,frozen,args,*,project_id=None):
    """Caller must recheck live project authorization immediately before this."""
    if config().get(server.id)!=server or frozen not in server.tools or server.direct and (not project_id or frozen.get('project_id')!=project_id):
        raise McpUnavailable('MCP tool policy was revoked or changed')
    token=credential(server)
    result=await _server_rpc(server,token,'tools/call',{'name':frozen['tool_name'],'arguments':args})
    if 'isError' in result and not isinstance(result['isError'],bool):
        raise mcp_transport.McpTransportError('Malformed MCP acknowledgement')
    if result.get('isError') is True:
        return {'error':'MCP tool reported failure'}
    content=result.get('content')
    if not isinstance(content,list) or not content or any(not isinstance(p,dict) or p.get('type')!='text' or not isinstance(p.get('text'),str) for p in content):
        return {'error':'MCP result has no supported text evidence'}
    # Redact the connector's own credential even if an operator's server echoes it.
    text='\n'.join(p['text'] for p in content)
    if token:text=text.replace(token,'[REDACTED]')
    data=text.encode()
    if not text.strip():return {'error':'MCP result has no usable text evidence'}
    if len(data)>MAX_OUTPUT_BYTES:
        return {'error':'MCP output exceeds the evidence resource limit'}
    return {'text':text}
