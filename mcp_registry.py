"""Operator-owned read-only MCP grants and authenticated discovery.

No endpoint comes from a project, tool schema, model response, or tool result.
Only explicitly configured, authenticated loopback servers are supported.
Remote annotations/descriptions are untrusted. A discovered schema must exactly
match the operator-pinned schema before a versioned per-tool grant is offered.
"""
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import os
import re
import time

import plugin_registry
import mcp_transport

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


def canonical(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def is_grant(key):
    return isinstance(key,str) and key.startswith('mcp:')


def alias(tool):
    return 'mcp_'+tool['server_id'].replace('-','_')+'_'+tool['digest'][:20]


def config():
    """Read only server-owned process configuration; never return secrets."""
    raw=os.getenv('CREW_MCP_REGISTRY_JSON','')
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
            if not isinstance(item,dict) or set(item)!={'id','endpoint','token_env','tools'}:raise ValueError()
            sid,endpoint,token_env,tools=(item[k] for k in ('id','endpoint','token_env','tools'))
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
                fingerprint=digest({'server':sid,'endpoint':endpoint,'credential_ref':token_env,'tool':t,'contract':VERSION})
                approved.append({'key':f'mcp:{sid}:{name}:{fingerprint[:20]}','digest':fingerprint,
                    'id':name,'name':f'{sid}: {name}','version':fingerprint[:12],'runtime':'mcp_read',
                    'server_id':sid,'tool_name':name,'description':desc,'parameters':deepcopy(schema),
                    'access':'Operator-allowlisted read-only MCP tool; arguments sent to configured connector',
                    'installed':True})
            result[sid]=Server(sid,endpoint,token_env,tuple(approved))
        if len({alias(t) for s in result.values() for t in s.tools})!=count:raise ValueError()
        return result
    except (ValueError,TypeError,KeyError,OverflowError,RecursionError):
        raise McpUnavailable('Invalid server-owned MCP configuration') from None


# Per-process cache contains only operator-approved, discovered descriptors.
_CACHE: dict[str,tuple[float,tuple]] = {}


def servers():
    configured=config()
    return [{'id':s.id,'approved_tools':len(s.tools)} for s in configured.values()]


def snapshot(enabled=None):
    try: configured=config()
    except McpUnavailable:return []
    selected=None if enabled is None else set(enabled)
    result=[]
    for sid,server in configured.items():
        try:credential(server)
        except McpUnavailable:continue
        cached=_CACHE.get(sid)
        if not cached or cached[0]<=time.monotonic():continue
        current={p['key']:p for p in server.tools}
        for descriptor in cached[1]:
            if current.get(descriptor['key'])==descriptor and (selected is None or descriptor['key'] in selected):
                result.append(deepcopy(descriptor))
    return result


def credential(server):
    token=os.getenv(server.token_env,'')
    if not token or len(token)>4096 or any(not 33<=ord(c)<=126 for c in token):
        raise McpUnavailable('MCP server credential unavailable')
    return token


async def discover(server_id):
    configured=config()
    server=configured.get(server_id)
    if server is None:raise McpUnavailable('MCP server is not configured')
    seen={};cursor=None
    try:
        token=credential(server)
        for _ in range(4):
            page=await mcp_transport.rpc(server.endpoint,token,'tools/list',{} if cursor is None else {'cursor':cursor})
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
            if not isinstance(annotations,dict) or annotations.get('readOnlyHint') is not True:continue
            if canonical(remote.get('inputSchema'))!=canonical(local['parameters']):continue
            approved.append(deepcopy(local))
        if config().get(server_id)!=server:raise McpUnavailable('MCP policy changed during discovery')
        _CACHE[server_id]=(time.monotonic()+TTL,tuple(approved))
        return deepcopy(approved)
    except (mcp_transport.McpTransportError,ValueError,TypeError,KeyError,OverflowError,RecursionError):
        _CACHE.pop(server_id,None)
        raise McpUnavailable('Authenticated MCP discovery failed or schema policy changed') from None


def check_selection(enabled, previous=()):
    """A stale enabled key may be removed; it cannot be newly authorized."""
    available={t['key'] for t in snapshot()}
    if any(is_grant(k) and k not in available and k not in previous for k in enabled):
        raise McpUnavailable('Discover and review the current version of this MCP tool before enabling it')


def validated_arguments(tool,args):
    plugin_registry.validate_arguments(tool['parameters'],args)
    if len(canonical(args))>8192:
        raise ValueError('MCP arguments exceed resource policy')


async def prepare_call(frozen,args):
    """Authenticated fresh discovery before calling, then return pinned target."""
    validated_arguments(frozen,args)
    server=config().get(frozen['server_id'])
    if server is None or frozen not in server.tools:raise McpUnavailable('MCP tool policy was revoked or changed')
    discovered=await discover(server.id)
    if frozen not in discovered:raise McpUnavailable('MCP tool no longer matches the pinned read-only schema')
    return server


async def call(server,frozen,args):
    """Caller must recheck live project authorization immediately before this."""
    if config().get(server.id)!=server or frozen not in server.tools:
        raise McpUnavailable('MCP tool policy was revoked or changed')
    token=credential(server)
    result=await mcp_transport.rpc(server.endpoint,token,'tools/call',{'name':frozen['tool_name'],'arguments':args})
    if 'isError' in result and not isinstance(result['isError'],bool):
        raise mcp_transport.McpTransportError('Malformed MCP acknowledgement')
    if result.get('isError') is True:
        return {'error':'MCP tool reported failure'}
    content=result.get('content')
    if not isinstance(content,list) or not content or any(not isinstance(p,dict) or p.get('type')!='text' or not isinstance(p.get('text'),str) for p in content):
        return {'error':'MCP result has no supported text evidence'}
    # Redact the connector's own credential even if an operator's server echoes it.
    text='\n'.join(p['text'] for p in content).replace(token,'[REDACTED]')
    data=text.encode()
    if not text.strip():return {'error':'MCP result has no usable text evidence'}
    if len(data)>MAX_OUTPUT_BYTES:
        return {'error':'MCP output exceeds the evidence resource limit'}
    return {'text':text}
