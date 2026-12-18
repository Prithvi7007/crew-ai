"""Bounded stateless, authenticated MCP JSON-RPC over loopback HTTP."""
import asyncio
import json
import math
import re
import uuid

import httpx

PROTOCOL = '2026-07-28'
MAX_RESPONSE = 262144
_ENDPOINT = re.compile(r'http://127\.0\.0\.1:([1-9][0-9]{3,4})/mcp')


class McpTransportError(RuntimeError):
    """Sanitized failure; never include connector-controlled text or credentials."""


def strict_json(data):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('Duplicate JSON key')
            result[key] = value
        return result

    def finite(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError('Nonfinite JSON number')
        return number

    return json.loads(data, object_pairs_hook=pairs, parse_float=finite,
                      parse_constant=lambda _: finite('nan'))


async def rpc(endpoint, token, method, params, *, relay_policy=None):
    match = _ENDPOINT.fullmatch(endpoint) if isinstance(endpoint, str) else None
    if not match or not 1024 <= int(match.group(1)) <= 65535:
        raise McpTransportError('Invalid MCP endpoint')
    if relay_policy is not None and (not isinstance(relay_policy,str) or not re.fullmatch(r'[0-9a-f]{64}',relay_policy)):
        raise McpTransportError('Invalid MCP relay policy')
    return await _rpc(endpoint,token,method,params,relay_policy=relay_policy)


async def _rpc(endpoint, token, method, params, *, hostname=None, relay_policy=None):
    """Private transport seam; only validated operator-owned relay targets may set hostname."""
    if not isinstance(token, str) or not token or len(token) > 4096 or any(not 33 <= ord(c) <= 126 for c in token):
        raise McpTransportError('Invalid MCP credential')
    if not isinstance(params, dict):
        raise McpTransportError('Invalid MCP arguments')
    if method == 'tools/list':
        if set(params) - {'cursor'} or ('cursor' in params and (not isinstance(params['cursor'], str) or not 0 < len(params['cursor']) <= 512)):
            raise McpTransportError('Invalid MCP arguments')
    elif method == 'tools/call':
        if set(params) != {'name', 'arguments'} or not isinstance(params['name'], str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', params['name']) or not isinstance(params['arguments'], dict):
            raise McpTransportError('Invalid MCP arguments')
    else:
        raise McpTransportError('Unsupported MCP method')
    request_id = uuid.uuid4().hex
    headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json',
               'Accept': 'application/json, text/event-stream', 'Accept-Encoding': 'identity',
               'Mcp-Protocol-Version': PROTOCOL, 'Mcp-Method': method}
    if hostname is not None:headers['Host']=hostname
    if relay_policy is not None:headers['X-Crew-Mcp-Relay-Policy']=relay_policy
    if method == 'tools/call':
        headers['Mcp-Name'] = params['name']
    try:
        body = json.dumps({'jsonrpc': '2.0', 'id': request_id, 'method': method,
                           'params': {**params, '_meta': {
                               'io.modelcontextprotocol/protocolVersion': PROTOCOL,
                               'io.modelcontextprotocol/clientInfo': {'name': 'CREW AI', 'version': '0.12-dev'},
                           }}}, allow_nan=False).encode()
        if len(body) > 65536:
            raise ValueError('Request limit')
        async with asyncio.timeout(12):
            async with httpx.AsyncClient(timeout=8, trust_env=False, follow_redirects=False) as client:
                async with client.stream('POST', endpoint, headers=headers, content=body, extensions={'sni_hostname':hostname} if hostname else {}) as response:
                    if response.status_code != 200 or response.headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json' or response.headers.get('content-encoding', 'identity').lower() != 'identity':
                        raise McpTransportError('Unsupported MCP HTTP response')
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(data) + len(chunk) > MAX_RESPONSE:
                            raise McpTransportError('MCP response exceeds limit')
                        data.extend(chunk)
        reply = strict_json(data)
        if not isinstance(reply, dict) or set(reply) != {'jsonrpc', 'id', 'result'} or reply['jsonrpc'] != '2.0' or reply['id'] != request_id or not isinstance(reply['result'], dict):
            raise McpTransportError('MCP request not acknowledged')
        result = reply['result']
        if result.get('resultType') == 'input_required':
            raise McpTransportError('MCP requires unsupported interaction')
        return result
    except (httpx.HTTPError, TimeoutError, UnicodeError, ValueError, TypeError, RecursionError, OverflowError):
        raise McpTransportError('MCP transport or response validation failed') from None
