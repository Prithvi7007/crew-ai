"""Read-only adapter for the existing private FastMCP Development Bridge."""
import asyncio
from dataclasses import dataclass, field
import os
from pathlib import PurePosixPath
import re
import uuid

import httpx

import mcp_connections
import mcp_registry as registry
import mcp_transport as transport
from mcp_remote_relay import create_gateway, reviewed_tools

ENV='CREW_MCP_BRIDGE_CONFIG_JSON'
UPSTREAM='http://127.0.0.1:8777/mcp'
VERSIONS=('2025-11-25','2025-06-18','2025-03-26')
REPOSITORIES=('crew_games','crew-dev-bridge','wedding','career-intelligence','bolt-ai')
CONTRACT=1
# Reviewed public source functions only. Never infer read-only status from a name,
# model request, or missing FastMCP annotations.
TOOLS={
    'crew_repo_status':('Read the isolated development checkout status, branch and revision.',()),
    'crew_read_file':('Read a UTF-8 source file and its SHA-256 from the isolated development checkout.',('path',)),
    'crew_diff':('Read the bounded working-tree diff of the isolated development checkout.',()),
    'crew_check_status':('Read the result of an existing isolated test job; do not initiate tests.',('job_id',)),
}


class BridgeConfigError(ValueError):
    pass


@dataclass(frozen=True)
class BridgeConfig:
    server: registry.Server
    entry: dict
    repository: str
    policy: str
    port: int
    ingress_token: str=field(repr=False)


def parse_config(raw):
    try:
        if not isinstance(raw,str) or len(raw.encode())>65536:raise ValueError()
        cfg=transport.strict_json(raw)
        if not isinstance(cfg,dict) or set(cfg)!={'id','port','token_env','repository','tools','reviewed_bridge_revision','policy_epoch'}:raise ValueError()
        if type(cfg['port']) is not int or not 1024<=cfg['port']<=65535 or cfg['port']==8777:raise ValueError()
        if cfg['repository'] not in REPOSITORIES:raise ValueError()
        if not isinstance(cfg['reviewed_bridge_revision'],str) or not re.fullmatch(r'[0-9a-f]{40}',cfg['reviewed_bridge_revision']):raise ValueError()
        if not isinstance(cfg['policy_epoch'],str) or not re.fullmatch(r'[0-9a-f]{32}',cfg['policy_epoch']):raise ValueError()
        names=cfg['tools']
        if not isinstance(names,list) or not names or any(not isinstance(n,str) or n not in TOOLS for n in names) or len(set(names))!=len(names):raise ValueError()
        entry={'id':cfg['id'],'endpoint':f"http://127.0.0.1:{cfg['port']}/mcp",'token_env':cfg['token_env'],'tools':[]}
        for name in names:
            description,fields=TOOLS[name]
            entry['tools'].append({'name':name,'description':description+' Repository: '+cfg['repository']+'.',
                'input_schema':{'type':'object','properties':{key:{'type':'string'} for key in fields},'required':list(fields),'additionalProperties':False},'read_only':True})
        server,=registry.parse_config(registry.canonical({'servers':[entry]}).decode()).values()
        token=os.getenv(server.token_env,'')
        if not mcp_connections.valid_token(token):raise ValueError()
        policy=registry.digest({'config':cfg,'entry':entry,'upstream':UPSTREAM,'versions':VERSIONS,'contract':CONTRACT})
        return BridgeConfig(server,entry,cfg['repository'],policy,cfg['port'],token)
    except (ValueError,TypeError,KeyError,OverflowError,RecursionError):
        raise BridgeConfigError('Invalid operator-owned Development Bridge adapter configuration or credential') from None


def catalog(config):
    """Nonsecret catalog, including the same policy enforced by the relay."""
    return {'servers':[{**config.entry,'relay_policy':config.policy}]}


def validate_args(config,tool,args):
    registry.validated_arguments(tool,args)
    if tool['tool_name']=='crew_check_status':
        if not re.fullmatch(r'[a-f0-9]{32}',args['job_id']):raise ValueError()
    if tool['tool_name']=='crew_read_file':
        path=args['path']
        if not path or len(path)>220 or '\\' in path or any(ord(c)<32 or ord(c)==127 for c in path):raise ValueError()
        parts=path.split('/')
        if any(not p or p.startswith('.') or p.lower() in {'secrets','credentials','node_modules','venv','__pycache__'} for p in parts):raise ValueError()
        if any(p.lower().endswith(('.pem','.key','.p12','.pfx','.sqlite','.db','.sqlite3')) or p.lower() in {'id_rsa','id_ed25519','github_token'} for p in parts):raise ValueError()
        if PurePosixPath(path).is_absolute():raise ValueError()


def matches(remote,tool):
    """Check the reviewed SDK string-argument signature, stripping only metadata.

    The legacy tool schemas do not declare readOnlyHint; only the four
    source-reviewed methods are eligible. No unreviewed semantic schema
    constraints or defaults are accepted.
    """
    schema=remote.get('inputSchema')
    if not isinstance(schema,dict) or set(schema)-{'type','properties','required','additionalProperties','title','description'} or schema.get('type')!='object' or schema.get('additionalProperties',False) is not False:return False
    required=schema.get('required',[])
    fields=TOOLS[tool['tool_name']][1]
    if not isinstance(required,list) or any(not isinstance(k,str) for k in required) or sorted(required)!=sorted(fields):return False
    props=schema.get('properties')
    if not isinstance(props,dict) or set(props)!={'repository',*fields}:return False
    for key,value in props.items():
        if not isinstance(value,dict) or set(value)-{'type','title','description','default'} or value.get('type')!='string':return False
        if key=='repository':
            if value.get('default')!='crew_games':return False
        elif 'default' in value:return False
    annotations=remote.get('annotations')
    if annotations is not None and (not isinstance(annotations,dict) or annotations.get('readOnlyHint',True) is not True or annotations.get('destructiveHint',False) is not False):return False
    return True


async def exchange(client,method,params,version=None):
    """Only the stateless legacy JSON HTTP profile required by this bridge."""
    notification=method=='notifications/initialized'
    rid=uuid.uuid4().hex
    data={'jsonrpc':'2.0','method':method,'params':params}
    if not notification:data['id']=rid
    headers={'Content-Type':'application/json','Accept':'application/json, text/event-stream','Accept-Encoding':'identity'}
    if version:headers['Mcp-Protocol-Version']=version
    body=registry.canonical(data)
    if len(body)>65536:raise transport.McpTransportError('Bridge request too large')
    try:
        async with client.stream('POST',UPSTREAM,headers=headers,content=body) as response:
            if 'mcp-session-id' in response.headers or response.headers.get('content-encoding','identity').lower()!='identity':
                raise transport.McpTransportError('Unsupported bridge HTTP profile')
            if notification:
                if response.status_code!=202:raise transport.McpTransportError('Bridge initialization not acknowledged')
                async for chunk in response.aiter_bytes():
                    if chunk:raise transport.McpTransportError('Unexpected notification response')
                return None
            if response.status_code!=200 or response.headers.get('content-type','').split(';')[0].strip().lower()!='application/json':
                raise transport.McpTransportError('Unsupported bridge HTTP response')
            raw=bytearray()
            async for chunk in response.aiter_bytes():
                if len(raw)+len(chunk)>transport.MAX_RESPONSE:raise transport.McpTransportError('Bridge response too large')
                raw.extend(chunk)
        reply=transport.strict_json(raw)
        if not isinstance(reply,dict) or set(reply)!={'jsonrpc','id','result'} or reply['jsonrpc']!='2.0' or reply['id']!=rid or not isinstance(reply['result'],dict):
            raise transport.McpTransportError('Bridge request not acknowledged')
        return reply['result']
    except (httpx.HTTPError,TimeoutError,UnicodeError,ValueError,TypeError,OverflowError,RecursionError):
        raise transport.McpTransportError('Bridge transport/response validation failed') from None


async def initialize(client):
    reply=await exchange(client,'initialize',{'protocolVersion':VERSIONS[0],'capabilities':{},'clientInfo':{'name':'CREW AI Bridge Adapter','version':'1'}})
    version=reply.get('protocolVersion')
    info=reply.get('serverInfo')
    caps=reply.get('capabilities')
    if version not in VERSIONS or not isinstance(info,dict) or info.get('name')!='CREW Development Bridge' or not isinstance(caps,dict) or not isinstance(caps.get('tools'),dict):
        raise transport.McpTransportError('Unexpected Development Bridge identity or protocol')
    await exchange(client,'notifications/initialized',{},version)
    return version


async def discovery(client,version,config):
    seen={};cursor=None
    for _ in range(4):
        page=await exchange(client,'tools/list',{'cursor':cursor} if cursor is not None else {},version)
        tools=page.get('tools')
        if not isinstance(tools,list) or len(seen)+len(tools)>128:raise transport.McpTransportError('Invalid bridge discovery')
        for tool in tools:
            if not isinstance(tool,dict) or not isinstance(tool.get('name'),str) or tool['name'] in seen:raise transport.McpTransportError('Invalid bridge tool list')
            seen[tool['name']]=tool
        cursor=page.get('nextCursor')
        if cursor is None:break
        if not isinstance(cursor,str) or not 0<len(cursor)<=512:raise transport.McpTransportError('Invalid bridge discovery cursor')
    else:raise transport.McpTransportError('Bridge discovery exceeded page limit')
    return [tool for tool in config.server.tools if tool['tool_name'] in seen and matches(seen[tool['tool_name']],tool)]


async def execute(config,method,params,tool):
    # No endpoint or upstream authentication is supplied by the caller. The
    # bridge is the pre-existing private loopback listener; never forward the
    # adapter bearer or expose the listener publicly.
    async with asyncio.timeout(9):
        async with httpx.AsyncClient(timeout=8,trust_env=False,follow_redirects=False) as client:
            version=await initialize(client)
            approved=await discovery(client,version,config)
            if method=='tools/list':return reviewed_tools(approved)
            if tool not in approved:raise transport.McpTransportError('Bridge tool policy mismatch')
            args=params['arguments']
            validate_args(config,tool,args)
            result=await exchange(client,'tools/call',{'name':tool['tool_name'],'arguments':{**args,'repository':config.repository}},version)
            if 'resultType' in result:raise transport.McpTransportError('Unsupported bridge result continuation')
            if result.get('isError',False) is True:
                return {'isError':True,'content':[{'type':'text','text':'Development Bridge reported tool failure'}]}
            if result.get('isError',False) is not False:raise transport.McpTransportError('Malformed bridge tool acknowledgement')
            content=result.get('content')
            if not isinstance(content,list) or not content or any(not isinstance(p,dict) or p.get('type')!='text' or not isinstance(p.get('text'),str) for p in content):
                raise transport.McpTransportError('Unsupported bridge tool result')
            return {'content':[{'type':'text','text':p['text']} for p in content],'isError':False}


def create_app(config):
    return create_gateway(config,execute,(config.ingress_token,),validate_args)


def main():
    import argparse
    import uvicorn
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog',action='store_true',help='Print the nonsecret CREW AI catalog and exit')
    args=parser.parse_args()
    try:config=parse_config(os.getenv(ENV,''))
    except BridgeConfigError as exc:raise SystemExit(str(exc)) from None
    if args.catalog:
        print(registry.canonical(catalog(config)).decode())
        return
    uvicorn.run(create_app(config),host='127.0.0.1',port=config.port,access_log=False,proxy_headers=False)


if __name__=='__main__':
    main()
