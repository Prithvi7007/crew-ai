"""Dedicated authenticated relay for explicitly approved scoped Bridge source edits.

The existing read adapter and model-callable catalog remain read-only.
This relay exposes exactly one mutation, never the raw Bridge tool surface.
"""
import asyncio
from dataclasses import dataclass, field
import hashlib
import os
import re

import httpx

import mcp_bridge_adapter as bridge
import mcp_connections
import mcp_registry as registry
import mcp_transport as transport
import mcp_write
from mcp_remote_relay import create_gateway

ENV = 'CREW_MCP_BRIDGE_WRITE_CONFIG_JSON'
WRITE = 'crew_write_file_scoped'
VERIFY = 'crew_verify_file_scoped'
SCOPE_FIELDS = ('repository', 'branch', 'head', 'path')
WRITE_FIELDS = (*SCOPE_FIELDS, 'content', 'expected_sha256')
SCHEMA = {'type': 'object', 'properties': {k: {'type': 'string'} for k in WRITE_FIELDS},
          'required': list(WRITE_FIELDS), 'additionalProperties': False}
DESCRIPTION = 'Write one operator-scoped UTF-8 source file on an exact feature branch and commit, then independently verify its SHA-256. No commit, push, or production access.'
CONTRACT = 1
FEATURE = re.compile(r'feature/[a-z0-9][a-z0-9._/-]{1,70}')
PATH_PART = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')
SENSITIVE = frozenset({'secrets', 'credentials', 'node_modules', 'venv', '__pycache__',
                       'id_rsa', 'id_ed25519', 'github_token', 'authorized_keys'})
HEAD = re.compile(r'[0-9a-f]{40}')
SHA = re.compile(r'[0-9a-f]{64}')


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    server: registry.Server
    entry: dict
    policy: str
    port: int
    ingress_token: str = field(repr=False)


def validate_scope(repository, branch, path):
    if not isinstance(repository, str) or repository not in bridge.REPOSITORIES:
        raise ValueError()
    if (not isinstance(branch, str) or not FEATURE.fullmatch(branch) or '..' in branch
        or '//' in branch or branch.endswith(('/', '.')) or '/.' in branch):
        raise ValueError()
    if (not isinstance(path, str) or not path or len(path) > 220 or
        any(not PATH_PART.fullmatch(part) or part.lower() in SENSITIVE or
            part.lower().endswith(('.pem','.key','.p12','.pfx','.db','.sqlite','.sqlite3'))
            for part in path.split('/'))):
        raise ValueError()


def parse_config(raw):
    """Only an operator-pinned grant/target; the upstream is fixed private loopback."""
    try:
        if not isinstance(raw, str) or len(raw.encode()) > 65536:
            raise ValueError()
        cfg = transport.strict_json(raw)
        if not isinstance(cfg, dict) or set(cfg) != {
            'grant_key', 'project_id', 'port', 'token_env', 'repository', 'branch',
            'path', 'reviewed_bridge_revision', 'policy_epoch'
        }:
            raise ValueError()
        validate_scope(cfg['repository'], cfg['branch'], cfg['path'])
        if not isinstance(cfg['grant_key'], str) or not mcp_write.KEY.fullmatch(cfg['grant_key']):
            raise ValueError()
        if not isinstance(cfg['project_id'], str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', cfg['project_id']):
            raise ValueError()
        port = cfg['port']
        if type(port) is not int or not 1024 <= port <= 65535 or port == 8777:
            raise ValueError()
        if not isinstance(cfg['token_env'], str) or not mcp_write.TOKEN_ENV.fullmatch(cfg['token_env']):
            raise ValueError()
        if not isinstance(cfg['reviewed_bridge_revision'], str) or not HEAD.fullmatch(cfg['reviewed_bridge_revision']):
            raise ValueError()
        if not isinstance(cfg['policy_epoch'], str) or not re.fullmatch(r'[0-9a-f]{32}', cfg['policy_epoch']):
            raise ValueError()
        token = os.getenv(cfg['token_env'], '')
        if not mcp_connections.valid_token(token) or len(token) < 32:
            raise ValueError()
        fixed = {k: cfg[k] for k in ('repository','branch','path')}
        endpoint = f'http://127.0.0.1:{port}/mcp'
        for read in (s for catalog in registry.catalogs() for s in catalog.values()):
            if read.endpoint == endpoint or read.token_env == cfg['token_env'] or os.getenv(read.token_env, '') == token:
                raise ValueError()
        entry = {'key':cfg['grant_key'], 'project_id':cfg['project_id'], 'endpoint':endpoint,
                 'token_env':cfg['token_env'], 'tool_name':WRITE, 'description':DESCRIPTION,
                 'input_schema':SCHEMA, 'fixed_arguments':fixed}
        policy = registry.digest({'config':cfg, 'entry':entry, 'upstream':bridge.UPSTREAM,
                                  'versions':bridge.VERSIONS, 'verify_tool':VERIFY, 'contract':CONTRACT})
        entry = {**entry, 'relay_policy':policy}
        # This descriptor is exclusively internal to the write gateway. Never
        # install it into mcp_registry (which accepts only reviewed reads).
        tool = {'tool_name':WRITE, 'description':DESCRIPTION, 'parameters':SCHEMA}
        server = registry.Server(cfg['grant_key'], endpoint, cfg['token_env'], (tool,))
        if token in registry.canonical(entry).decode():
            raise ValueError()
        return Config(server, entry, policy, port, token)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        raise ConfigError('Invalid operator-owned scoped Bridge write relay configuration or credential') from None


def catalog(config):
    return {'grants':[config.entry]}


def validate_args(config, tool, args):
    registry.validated_arguments(tool, args, max_bytes=mcp_write.MAX_ARGS)
    if any(args[k] != v for k, v in config.entry['fixed_arguments'].items()):
        raise ValueError()
    if not HEAD.fullmatch(args['head']) or (args['expected_sha256'] != 'NEW' and not SHA.fullmatch(args['expected_sha256'])):
        raise ValueError()
    if '\x00' in args['content']:
        raise ValueError()
    args['content'].encode('utf-8')


def matches(remote, fields, read_only):
    """Source-reviewed exact FastMCP signature; never infer authority from a name."""
    schema = remote.get('inputSchema')
    if (not isinstance(schema, dict) or set(schema)-{'type','properties','required','additionalProperties','title','description'}
        or schema.get('type') != 'object' or schema.get('additionalProperties',False) is not False):
        return False
    required = schema.get('required')
    props = schema.get('properties')
    if (not isinstance(required,list) or any(not isinstance(k,str) for k in required)
        or sorted(required) != sorted(fields) or not isinstance(props,dict) or set(props) != set(fields)):
        return False
    if any(not isinstance(v,dict) or set(v)-{'type','title','description'} or v.get('type')!='string' for v in props.values()):
        return False
    annotations = remote.get('annotations')
    return annotations is None or (isinstance(annotations,dict)
           and annotations.get('readOnlyHint',read_only) is read_only
           and (annotations.get('destructiveHint',False) is False if read_only else
                type(annotations.get('destructiveHint',True)) is bool))


async def discover(client, version):
    seen = {}
    cursor = None
    for _ in range(4):
        page = await bridge.exchange(client,'tools/list',{'cursor':cursor} if cursor is not None else {},version)
        tools = page.get('tools')
        if not isinstance(tools,list) or len(seen)+len(tools)>128:
            raise transport.McpTransportError('Invalid scoped Bridge discovery')
        for tool in tools:
            if not isinstance(tool,dict) or not isinstance(tool.get('name'),str) or tool['name'] in seen:
                raise transport.McpTransportError('Invalid scoped Bridge discovery')
            seen[tool['name']] = tool
        cursor = page.get('nextCursor')
        if cursor is None:
            break
        if not isinstance(cursor,str) or not 0<len(cursor)<=512:
            raise transport.McpTransportError('Invalid scoped Bridge discovery cursor')
    else:
        raise transport.McpTransportError('Scoped Bridge discovery exceeded page limit')
    if not (WRITE in seen and VERIFY in seen and matches(seen[WRITE],WRITE_FIELDS,False)
            and matches(seen[VERIFY],SCOPE_FIELDS,True)):
        raise transport.McpTransportError('Scoped Bridge contract missing or changed')


def receipt(result):
    """Accept only a single exact JSON-object receipt; never forward upstream text."""
    try:
        if 'resultType' in result or result.get('isError',False) is not False:
            raise ValueError()
        content = result.get('content')
        if not isinstance(content,list) or len(content)!=1 or not isinstance(content[0],dict) or content[0].get('type')!='text' or not isinstance(content[0].get('text'),str):
            raise ValueError()
        data = transport.strict_json(content[0]['text'])
        if not isinstance(data,dict):
            raise ValueError()
        if 'structuredContent' in result and result['structuredContent'] not in (data,{'result':data}):
            raise ValueError()
        return data
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,RecursionError):
        raise transport.McpTransportError('Invalid or unsuccessful scoped Bridge receipt') from None


def observed(result, scope, expected):
    value = receipt(result)
    if set(value) != {*scope,'sha256','production_access'} or any(value[k] != v for k,v in scope.items()) or value['production_access'] is not False or value['sha256'] != expected:
        raise transport.McpTransportError('Scoped Bridge precondition or postcondition mismatch')
    return value


async def execute(config, method, params, tool):
    # The bearer is used only on the app -> relay connection. Never forward it
    # into the existing private Bridge process or return source content.
    async with asyncio.timeout(9):
        async with httpx.AsyncClient(timeout=8,trust_env=False,follow_redirects=False) as client:
            version = await bridge.initialize(client)
            await discover(client, version)
            if method == 'tools/list':
                return {'tools':[{'name':WRITE,'description':DESCRIPTION,'inputSchema':SCHEMA,
                                  'annotations':{'readOnlyHint':False,'destructiveHint':True,'idempotentHint':False}}]}
            args = params['arguments']
            validate_args(config,tool,args)
            scope = {k:args[k] for k in SCOPE_FIELDS}
            before = args['expected_sha256']
            desired = hashlib.sha256(args['content'].encode()).hexdigest()
            # Pending approval has already been atomically claimed by CREW AI.
            # A stale precondition never invokes the mutation; provider rechecks
            # it under its workspace lock to close the check/use race.
            prior = await bridge.exchange(client,'tools/call',{'name':VERIFY,'arguments':scope},version)
            observed(prior, scope, before)
            reply = await bridge.exchange(client,'tools/call',{'name':WRITE,'arguments':args},version)
            written = receipt(reply)
            expected = {**scope,'sha256':desired,'before_sha256':before,
                        'production_access':False,'changed':before!=desired}
            if (set(written) != set(expected) or written['production_access'] is not False
                or type(written['changed']) is not bool or written != expected):
                raise transport.McpTransportError('Scoped Bridge write acknowledgement mismatch')
            # Independently read the postcondition in a separate scoped call.
            # A lost/differing verification returns failure, never re-dispatch.
            after = await bridge.exchange(client,'tools/call',{'name':VERIFY,'arguments':scope},version)
            verified = observed(after, scope, desired)
            proof = {**verified,'before_sha256':before,'changed':before!=desired,
                     'verification':'separate_scoped_read'}
            return {'isError':False,'content':[{'type':'text','text':registry.canonical(proof).decode()}]}


def create_app(config):
    return create_gateway(config, execute, (config.ingress_token,), validate_args,
                          max_argument_bytes=mcp_write.MAX_ARGS)


def main():
    import argparse
    import uvicorn
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog',action='store_true',help='Print nonsecret explicit write grant and exit')
    args = parser.parse_args()
    try:
        config = parse_config(os.getenv(ENV,''))
    except ConfigError as exc:
        raise SystemExit(str(exc)) from None
    if args.catalog:
        print(registry.canonical(catalog(config)).decode())
        return
    uvicorn.run(create_app(config),host='127.0.0.1',port=config.port,access_log=False,proxy_headers=False)


if __name__ == '__main__':
    main()
