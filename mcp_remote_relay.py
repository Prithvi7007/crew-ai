"""Opt-in, one-destination loopback relay for reviewed stateless HTTPS MCP tools."""
import asyncio
from dataclasses import dataclass, field
import hmac
import ipaddress
import os
import re
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import mcp_connections
import mcp_registry as registry
import mcp_transport as transport

ENV='CREW_MCP_RELAY_CONFIG_JSON'
MAX_REQUEST=65536
DOMAIN=re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?')
PATH=re.compile(r'/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+/?')


class RelayConfigError(ValueError):
    pass


@dataclass(frozen=True)
class RelayConfig:
    server: registry.Server
    hostname: str
    ip_url: str
    policy: str
    ingress_token: str=field(repr=False)
    upstream_token: str=field(repr=False)

    @property
    def port(self):
        return int(urlsplit(self.server.endpoint).port)


def parse_config(raw):
    """Only public IPv4 pins, HTTPS/443, explicit DNS name and simple path."""
    try:
        if not isinstance(raw,str) or len(raw.encode())>65536:raise ValueError()
        cfg=transport.strict_json(raw)
        if not isinstance(cfg,dict) or set(cfg)!={'server','upstream','policy_epoch'}:raise ValueError()
        if not isinstance(cfg['policy_epoch'],str) or not re.fullmatch(r'[0-9a-f]{32}',cfg['policy_epoch']):raise ValueError()
        entry=cfg['server']
        if not isinstance(entry,dict) or set(entry)!={'id','endpoint','token_env','tools'}:raise ValueError()
        server,=registry.parse_config(registry.canonical({'servers':[entry]}).decode()).values()
        upstream=cfg['upstream']
        if not isinstance(upstream,dict) or set(upstream)!={'url','ipv4','token_env'}:raise ValueError()
        url=upstream['url']
        if not isinstance(url,str) or len(url)>2048 or not url.isascii():raise ValueError()
        parsed=urlsplit(url)
        hostname=parsed.hostname
        if not hostname or len(hostname)>253 or not DOMAIN.fullmatch(hostname):raise ValueError()
        if parsed.scheme!='https' or parsed.netloc!=hostname or not PATH.fullmatch(parsed.path) or url!='https://'+hostname+parsed.path:raise ValueError()
        if not isinstance(upstream['ipv4'],str):raise ValueError()
        address=ipaddress.IPv4Address(upstream['ipv4'])
        if not address.is_global or address.is_multicast or address.is_reserved or address.is_loopback or address.is_link_local or address.is_unspecified:raise ValueError()
        token_env=upstream['token_env']
        if not isinstance(token_env,str) or not registry.TOKEN_VAR.fullmatch(token_env) or token_env==server.token_env:raise ValueError()
        ingress=os.getenv(server.token_env,'');token=os.getenv(token_env,'')
        if not mcp_connections.valid_token(ingress) or not mcp_connections.valid_token(token) or ingress==token:raise ValueError()
        return RelayConfig(server,hostname,'https://'+str(address)+parsed.path,registry.digest(cfg),ingress,token)
    except (ValueError,TypeError,KeyError,OverflowError,RecursionError):
        raise RelayConfigError('Invalid operator-owned MCP relay configuration or credential') from None


async def remote_rpc(config,method,params):
    # The network target is the numeric public IP; HTTP Host and TLS SNI/
    # certificate validation retain the reviewed hostname. No DNS resolution,
    # proxies, redirects, user-supplied routing or inbound bearer forwarding.
    return await transport._rpc(config.ip_url,config.upstream_token,method,params,hostname=config.hostname)


async def discover(config):
    async def upstream(_server,_token,method,params):
        return await remote_rpc(config,method,params)
    return await registry._discover(config.server,config.upstream_token,rpc=upstream)


def contains_secret(value,secrets):
    if isinstance(value,str):return any(secret in value for secret in secrets)
    if isinstance(value,list):return any(contains_secret(v,secrets) for v in value)
    if isinstance(value,dict):return any(contains_secret(k,secrets) or contains_secret(v,secrets) for k,v in value.items())
    return False


def failure(status):
    return JSONResponse({'error':'MCP relay request rejected' if status<500 else 'MCP upstream unavailable or policy mismatch'},status_code=status)


def reviewed_tools(approved):
    return {'tools':[{'name':t['tool_name'],'description':t['description'],'inputSchema':t['parameters'],'annotations':{'readOnlyHint':True}} for t in approved]}


async def execute_remote(config,method,params,tool):
    approved=await discover(config)
    if method=='tools/list':return reviewed_tools(approved)
    if tool not in approved:raise transport.McpTransportError('MCP tool policy mismatch')
    return await remote_rpc(config,method,params)


def create_app(config):
    return create_gateway(config,execute_remote,(config.ingress_token,config.upstream_token))


def create_gateway(config,execute,secret_values,validate=None,*,max_argument_bytes=8192):
    """Shared authenticated, policy-bound loopback ingress for reviewed adapters."""
    capacity=asyncio.Semaphore(4)

    async def handle(request: Request):
        if request.headers.get('host')!=f'127.0.0.1:{config.port}' or 'origin' in request.headers:
            return failure(403)
        supplied=request.headers.get('authorization','')
        if not supplied.isascii() or not hmac.compare_digest(supplied,'Bearer '+config.ingress_token):
            return failure(401)
        if request.headers.get('x-crew-mcp-relay-policy')!=config.policy:
            return failure(403)
        if (request.headers.get('content-type','').split(';')[0].strip().lower()!='application/json'
                or request.headers.get('content-encoding','identity').lower()!='identity'
                or request.headers.get('mcp-protocol-version')!=transport.PROTOCOL):
            return failure(400)
        if capacity.locked():return failure(503)
        async with capacity:
            try:
                async with asyncio.timeout(10):
                    body=bytearray()
                    async for chunk in request.stream():
                        if len(body)+len(chunk)>MAX_REQUEST:return failure(413)
                        body.extend(chunk)
                    try:
                        envelope=transport.strict_json(body)
                        if not isinstance(envelope,dict) or set(envelope)!={'jsonrpc','id','method','params'} or envelope['jsonrpc']!='2.0':raise ValueError()
                        rid,method,params=envelope['id'],envelope['method'],envelope['params']
                        if not isinstance(rid,str) or not re.fullmatch(r'[0-9a-f]{32}',rid) or method not in ('tools/list','tools/call') or request.headers.get('mcp-method')!=method or not isinstance(params,dict):raise ValueError()
                        meta=params.pop('_meta',None)
                        if not isinstance(meta,dict) or meta.get('io.modelcontextprotocol/protocolVersion')!=transport.PROTOCOL:raise ValueError()
                        tool=None
                        if method=='tools/list':
                            if params or 'mcp-name' in request.headers:raise ValueError()
                        else:
                            if set(params)!={'name','arguments'} or not isinstance(params['name'],str) or request.headers.get('mcp-name')!=params['name']:raise ValueError()
                            tool=next((t for t in config.server.tools if t['tool_name']==params['name']),None)
                            if tool is None:raise ValueError()
                            registry.validated_arguments(tool,params['arguments'],max_bytes=max_argument_bytes)
                            if contains_secret(params['arguments'],secret_values):raise ValueError()
                            if validate:validate(config,tool,params['arguments'])
                    except (ValueError,TypeError,KeyError,OverflowError,RecursionError):
                        return failure(400)
                    result=await execute(config,method,params,tool)
                    if contains_secret(result,secret_values):return failure(502)
                    data={'jsonrpc':'2.0','id':rid,'result':result}
                    if len(registry.canonical(data))>transport.MAX_RESPONSE:return failure(502)
                    return JSONResponse(data)
            except ClientDisconnect:
                return failure(400)
            except (transport.McpTransportError,ValueError,TypeError,KeyError,TimeoutError,OverflowError,RecursionError):
                return failure(502)

    return Starlette(routes=[Route('/mcp',handle,methods=['POST'])])


def main():
    import argparse
    import uvicorn
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--policy',action='store_true',help='Print the nonsecret reviewed policy digest and exit')
    args=parser.parse_args()
    try:config=parse_config(os.getenv(ENV,''))
    except RelayConfigError as exc:raise SystemExit(str(exc)) from None
    if args.policy:
        print(config.policy)
        return
    uvicorn.run(create_app(config),host='127.0.0.1',port=config.port,access_log=False,proxy_headers=False)


if __name__=='__main__':
    main()
