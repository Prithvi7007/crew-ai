"""Direct, user-reviewed Streamable HTTP MCP connectors. No relay per connector.

Reviewed public HTTPS, supported isolated package connectors, and exact operator-
allowlisted loopback MCP endpoints for Engine V2 are allowed.
Development Bridge endpoints and operations are not product connectors.
Discovery never invokes tools; everything starts disabled. Credentials stay in
service-owned files. The model cannot register connectors or grant permissions.
"""
import asyncio
import ipaddress
import json
import os
import re
import secrets
import socket
import stat
import tempfile
import uuid
from urllib.parse import urlsplit

import httpx
import mcp_connections
import mcp_transport as transport
import plugin_registry

LOCAL='http://127.0.0.1:8777/mcp'
_PRIVATE_URL=re.compile(r'http://127\.0\.0\.1:([1-9][0-9]{3,4})/mcp')
_RESERVED_PORTS={8091,8092,8777,18080,18181}
VERSIONS=('2025-11-25','2025-06-18','2025-03-26',transport.PROTOCOL)
ID=re.compile(r'direct-[0-9a-f]{16}')
NAME=re.compile(r'[A-Za-z0-9_.-]{1,80}')
MAX_RECORD=524288
LOCK=asyncio.Lock()

class Unavailable(ValueError):pass

def digest(v):
    import mcp_registry
    return mcp_registry.digest(v)

def bridge_tool(name):
    # These namespaces belong to the external Development Bridge. Never
    # expose them through product-discovered catalogs, even via a relay.
    return isinstance(name,str) and name.startswith(('crew_', 'rea_', 'wedding_'))

def package_endpoint(value):
    return isinstance(value,str) and value.startswith('package:')

def _private_url(value):
    m=_PRIVATE_URL.fullmatch(value) if isinstance(value,str) else None
    return bool(m and 1024<=int(m.group(1))<=65535 and int(m.group(1)) not in _RESERVED_PORTS)

def private_endpoint(value):
    """Only the service operator can provision exact local MCP URLs.

    This is not general access to local/private IPs. The operator must bind the
    remote connector via an authenticated private tunnel on this exact port.
    """
    if not _private_url(value):return False
    raw=os.getenv('CREW_MCP_PRIVATE_ENDPOINTS_JSON','')
    if not raw:return False
    try:
        if len(raw.encode())>8192:raise ValueError()
        items=transport.strict_json(raw)
        if (not isinstance(items,list) or len(items)>8 or any(not _private_url(x) for x in items)
                or len(set(items))!=len(items)):raise ValueError()
        return value in items
    except (TypeError,ValueError,OverflowError,RecursionError):raise Unavailable('Invalid operator private MCP allowlist') from None

def endpoint(value):
    if package_endpoint(value):
        try:
            from engine_v2.package_worker import validate_endpoint
            validate_endpoint(value)
            return value
        except (ImportError,ValueError):raise Unavailable('Unsupported MCP package endpoint') from None
    if not isinstance(value,str) or not value.isascii() or len(value)>2048:raise Unavailable('Invalid MCP endpoint')
    if private_endpoint(value):return value
    try:p=urlsplit(value)
    except ValueError:raise Unavailable('Invalid MCP endpoint') from None
    host=p.hostname
    if (p.scheme!='https' or not host or p.netloc!=host or not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*',host)
            or not re.fullmatch(r'/[A-Za-z0-9_./~-]+',p.path) or any(x in ('.','..') for x in p.path.split('/'))
            or p.query or p.fragment or value!='https://'+host+p.path):
        raise Unavailable('Use public HTTPS or an operator-approved private MCP endpoint')
    return value

def valid_credential(url,token):
    # Absence of a bearer is allowed only for validated direct HTTPS servers.
    # Keep managed/relay and isolated package credentials mandatory; do not
    # weaken the shared service credential validator or accept whitespace/null.
    if _private_url(url):return private_endpoint(url) and mcp_connections.valid_token(token) and len(token)>=32
    return (isinstance(token,str) and token=='' and url.startswith('https://')
            or mcp_connections.valid_token(token))

async def target(value):
    value=endpoint(value)
    if package_endpoint(value):raise Unavailable('Package connectors cannot use HTTP transport')
    if private_endpoint(value):return value,None
    p=urlsplit(value)
    try:
        rows=await asyncio.wait_for(asyncio.to_thread(socket.getaddrinfo,p.hostname,443,socket.AF_INET,socket.SOCK_STREAM),5)
        addresses={ipaddress.IPv4Address(r[4][0]) for r in rows}
        if not addresses or any(not a.is_global or a.is_multicast or a.is_reserved for a in addresses):raise ValueError()
        return 'https://'+str(sorted(addresses)[0])+p.path,p.hostname
    except (OSError,ValueError,TimeoutError):raise Unavailable('MCP endpoint must resolve only to public IPv4 addresses') from None

class Session:
    def __init__(self,client,url,hostname,token):
        self.client,self.url,self.hostname,self.token=client,url,hostname,token
        self.session=None;self.version=None
    async def exchange(self,method,params,notification=False):
        rid=uuid.uuid4().hex
        body={'jsonrpc':'2.0','method':method,'params':params}
        if not notification:body['id']=rid
        data=json.dumps(body,allow_nan=False,ensure_ascii=False,separators=(',',':')).encode()
        if len(data)>65536:raise Unavailable('MCP request too large')
        headers={'Content-Type':'application/json','Accept':'application/json, text/event-stream','Accept-Encoding':'identity'}
        if self.hostname:headers['Host']=self.hostname
        if self.token:headers['Authorization']='Bearer '+self.token
        if self.session:headers['Mcp-Session-Id']=self.session
        if self.version:headers['Mcp-Protocol-Version']=self.version
        extensions={'sni_hostname':self.hostname} if self.hostname else {}
        try:
            async with self.client.stream('POST',self.url,headers=headers,content=data,extensions=extensions) as r:
                if r.headers.get('content-encoding','identity').lower()!='identity':raise ValueError()
                if method=='initialize':
                    sid=r.headers.get('mcp-session-id')
                    if sid is not None and (not 1<=len(sid)<=512 or not all(33<=ord(c)<=126 for c in sid)):raise ValueError()
                    self.session=sid
                elif r.headers.get('mcp-session-id',self.session)!=self.session:raise ValueError()
                if notification:
                    if r.status_code!=202:raise ValueError()
                    return None
                if r.status_code!=200:raise ValueError()
                content=r.headers.get('content-type','').split(';')[0].strip().lower()
                raw=bytearray()
                if content=='application/json':
                    async for chunk in r.aiter_bytes():
                        raw.extend(chunk)
                        if len(raw)>transport.MAX_RESPONSE:raise ValueError()
                    reply=transport.strict_json(raw)
                elif content=='text/event-stream':
                    # Parse bounded SSE until our JSON-RPC response, ignoring
                    # notifications. Never process a server request or follow a URL.
                    event=[]; pending=b''; seen=0; reply=None
                    async for chunk in r.aiter_bytes():
                        seen+=len(chunk)
                        if seen>transport.MAX_RESPONSE:raise ValueError()
                        pending+=chunk
                        while b'\n' in pending:
                            line,pending=pending.split(b'\n',1);line=line.rstrip(b'\r')
                            if line.startswith(b'data:'):event.append(line[5:].lstrip(b' '))
                            elif not line and event:
                                obj=transport.strict_json(b'\n'.join(event));event=[]
                                if isinstance(obj,dict) and obj.get('id')==rid:reply=obj;break
                        if reply is not None:break
                else:raise ValueError()
            if not isinstance(reply,dict) or reply.get('jsonrpc')!='2.0' or reply.get('id')!=rid or set(reply)!={'jsonrpc','id','result'} or not isinstance(reply['result'],dict) or reply['result'].get('resultType')=='input_required':raise ValueError()
            return reply['result']
        except (httpx.HTTPError,TimeoutError,ValueError,TypeError,UnicodeError,RecursionError,OverflowError):
            raise Unavailable('MCP transport or protocol response failed') from None
    async def initialize(self):
        result=await self.exchange('initialize',{'protocolVersion':VERSIONS[0],'capabilities':{},'clientInfo':{'name':'CREW AI','version':'0.18'}})
        info=result.get('serverInfo',{})
        if isinstance(info,dict) and isinstance(info.get('name'),str) and 'development bridge' in info['name'].lower():
            raise Unavailable('Development Bridge is not a product connector')
        self.version=result.get('protocolVersion')
        if self.version not in VERSIONS or not isinstance(result.get('capabilities',{}),dict):raise Unavailable('Unsupported MCP protocol')
        await self.exchange('notifications/initialized',{},True)
    async def close(self):
        if self.session:
            # Best-effort protocol session cleanup; never retry a tool.
            headers={'Mcp-Session-Id':self.session,'Mcp-Protocol-Version':self.version}
            if self.hostname:headers['Host']=self.hostname
            if self.token:headers['Authorization']='Bearer '+self.token
            try:
                async with self.client.stream('DELETE',self.url,headers=headers,extensions={'sni_hostname':self.hostname} if self.hostname else {}) as _:pass
            except (httpx.HTTPError,TimeoutError):pass

async def _request_session(s,record,method,params,expected):
    if method=='tools/list' or expected is not None:
        items=[];cursor=None;seen=set();cursors=set()
        for _ in range(8):
            page=await s.exchange('tools/list',{} if cursor is None else {'cursor':cursor})
            tools=page.get('tools')
            if not isinstance(tools,list) or len(tools)+len(items)>256:raise Unavailable('MCP tool catalog exceeds supported size')
            for t in tools:
                if not isinstance(t,dict) or not isinstance(t.get('name'),str) or t['name'] in seen:raise Unavailable('Invalid or duplicate MCP tool')
                seen.add(t['name']);items.append(t)
            cursor=page.get('nextCursor')
            if cursor is None:break
            if not isinstance(cursor,str) or not 0<len(cursor)<=512 or cursor in cursors:raise Unavailable('Invalid MCP cursor')
            cursors.add(cursor)
        else:raise Unavailable('MCP tool catalog exceeds supported size')
        if method=='tools/list':return {'tools':items}
        # Legacy calls retain the exact reviewed contract pre-dispatch check.
        target_tool=next((normalized(t,False) for t in items if t['name']==params['name']),None)
        if not target_tool or target_tool['fingerprint']!=expected:raise Unavailable('MCP tool contract changed')
        if load(record['id'])!=record:raise Unavailable('MCP permission changed during discovery')
    if method!='tools/call':raise Unavailable('Unsupported MCP method')
    return await s.exchange(method,params)

async def request(record,method,params,*,expected=None):
    if method=='tools/call' and _private_url(record['endpoint']):raise Unavailable('Private MCP invocation requires Engine V2')
    if method=='tools/call' and (not isinstance(expected,str) or not re.fullmatch('[0-9a-f]{64}',expected)):
        raise Unavailable('An exact reviewed tool contract is required')
    try:
        async with asyncio.timeout(35):
            if package_endpoint(record['endpoint']):
                from engine_v2.package_worker import open_wire_session
                async with open_wire_session(record['endpoint'],record['token']) as session:
                    return await _request_session(session,record,method,params,expected)
            url,hostname=await target(record['endpoint'])
            async with httpx.AsyncClient(timeout=8,trust_env=False,follow_redirects=False) as c:
                session=Session(c,url,hostname,record['token'])
                await session.initialize()
                try:return await _request_session(session,record,method,params,expected)
                finally:await session.close()
    except (TimeoutError,httpx.HTTPError,ImportError,ValueError):raise Unavailable('MCP request timed out or failed') from None

def normalized(t,local):
    name=t['name']
    if local or not NAME.fullmatch(name) or bridge_tool(name):return None
    annotations=t.get('annotations',{})
    if not isinstance(annotations,dict):return None
    read=(annotations.get('readOnlyHint') is True and annotations.get('destructiveHint') is not True
          and ('destructiveHint' not in annotations or type(annotations['destructiveHint']) is bool))
    raw=t.get('inputSchema')
    if not isinstance(raw,dict) or set(raw)-{'type','properties','required','additionalProperties','title','description'} or raw.get('type')!='object' or raw.get('additionalProperties',False) is not False or not isinstance(raw.get('properties'),dict):return None
    try:
        props={}
        for k,v in raw['properties'].items():
            if not isinstance(k,str) or not re.fullmatch('[a-zA-Z_][a-zA-Z0-9_]{0,63}',k):return None
            if not isinstance(v,dict) or set(v)-{'type','title','description','default','enum'}:return None
            props[k]={a:b for a,b in v.items() if a in ('type','description','enum')}
        required=raw.get('required',[])
        if not isinstance(required,list) or any(not isinstance(k,str) or k not in props for k in required):return None
        schema={'type':'object','properties':props,'required':required,'additionalProperties':False}
        plugin_registry.validate_schema(schema)
        if len(json.dumps(schema,ensure_ascii=False).encode())>8192:return None
        desc=t.get('description') or name
        if not isinstance(desc,str):return None
        return {'name':name,'description':desc[:512],'parameters':schema,'read_allowed':read,'fingerprint':digest(t)}
    except (ValueError,TypeError,OverflowError,RecursionError):return None

def normalized_discovery(t):
    # V1's primitive-schema restriction is not a V2 connection restriction.
    # V2 reviews exact full schemas through the SDK. Preserve existing V1
    # descriptor fingerprints for legacy primitive tools; complex schemas are
    # marked V2-only and cannot be reviewed or dispatched through V1.
    if bridge_tool(t.get('name')):return None
    try:
        from engine_v2.catalog import normalize_catalog
        catalog=normalize_catalog('setup',[t])
        if not catalog.tools:return None
        tool=catalog.tools[0]
    except ImportError:
        return normalized(t,False)
    legacy=normalized(t,False)
    if legacy:return legacy
    if len(tool.name)>256 or len(json.dumps(tool.input_schema,ensure_ascii=False).encode())>32768:return None
    return {'name':tool.name,'description':tool.description[:512],'parameters':tool.input_schema,
            'read_allowed':tool.risk=='read','fingerprint':digest(t),'v2_only':True}

def secret_bearing(value,token):
    if not token:return False
    if isinstance(value,str):return token in value
    if isinstance(value,list):return any(secret_bearing(item,token) for item in value)
    if isinstance(value,dict):return any(secret_bearing(k,token) or secret_bearing(v,token) for k,v in value.items())
    return False

async def discover(record):
    page=await request(record,'tools/list',{})
    tools=[]
    for t in page['tools']:
        # A malicious/buggy server must not echo its credential into UI or model.
        if secret_bearing(t,record['token']):continue
        n=normalized_discovery(t)
        if n:tools.append(n)
    return tools

def path(identifier,create=False):
    if not isinstance(identifier,str) or not ID.fullmatch(identifier):raise Unavailable('Invalid MCP connector')
    d=mcp_connections.directory(create)
    return None if d is None else d/(identifier+'.direct.json')

def load(identifier):
    try:
        p=path(identifier)
        if p is None:return None
        try:fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        except FileNotFoundError:return None
        with os.fdopen(fd,'rb') as f:
            s=os.fstat(f.fileno())
            if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.geteuid() or s.st_mode&0o077:raise ValueError()
            b=f.read(MAX_RECORD+1)
        if len(b)>MAX_RECORD:raise ValueError()
        r=transport.strict_json(b)
        if set(r)!={'id','endpoint','token','epoch','tools','reviews'} or r['id']!=identifier or not isinstance(r['tools'],list) or not isinstance(r['reviews'],dict) or not re.fullmatch('[0-9a-f]{64}',r['epoch']):raise ValueError()
        endpoint(r['endpoint'])
        if not valid_credential(r['endpoint'],r['token']):raise ValueError()
        return r
    except (OSError,ValueError,TypeError,KeyError,RecursionError):raise Unavailable('MCP connector storage unavailable') from None

def records():
    try:
        d=mcp_connections.directory()
        if d is None:return []
        out=[]
        for p in sorted(d.glob('direct-*.direct.json')):
            try:
                r=load(p.name.removesuffix('.direct.json'))
                if r:out.append(r)
            except Unavailable:continue
        return out
    except (OSError,mcp_connections.ConnectionError):return []

def save(r):
    p=path(r['id'],True);b=json.dumps(r,ensure_ascii=False,separators=(',',':')).encode()
    if len(b)>MAX_RECORD:raise Unavailable('MCP connector catalog too large')
    fd,tmp=tempfile.mkstemp(prefix='.direct-',dir=p.parent)
    try:
        with os.fdopen(fd,'wb') as f:os.fchmod(f.fileno(),0o600);f.write(b);f.flush();os.fsync(f.fileno())
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

def view(r):
    return {'id':r['id'],'endpoint':r['endpoint'],'transport':'stdio' if package_endpoint(r['endpoint']) else 'streamable_http','name':'Google Maps (package)' if package_endpoint(r['endpoint']) else urlsplit(r['endpoint']).hostname,'tools':[{**t,'review':v if (v:=r['reviews'].get(t['name'])) and v['fingerprint']==t['fingerprint'] and not secret_bearing(v,r['token']) else None} for t in r['tools'] if not bridge_tool(t['name']) and not secret_bearing(t,r['token'])]}

async def connect(url,token):
    if package_endpoint(url):raise Unavailable('Submit an explicitly supported package configuration instead')
    return await _connect(endpoint(url),token)

async def connect_config(config):
    from engine_v2.package_worker import parse_config
    parsed=parse_config(config)
    return await _connect(endpoint(parsed.endpoint),parsed.token)

async def _connect(url,token):
    if not valid_credential(url,token) or secret_bearing(url,token):raise Unavailable('Supply any required MCP credential separately from the endpoint')
    async with LOCK:
        if len(records())>=mcp_connections.MAX_DIRECT_CONNECTORS:raise Unavailable('Disconnect an existing MCP server before adding another')
        if any(r['endpoint']==url for r in records()):raise Unavailable('This MCP server is already connected')
        r={'id':'direct-'+secrets.token_hex(8),'endpoint':url,'token':token,'epoch':secrets.token_hex(32),'tools':[],'reviews':{}}
        r['tools']=await discover(r)
        if not r['tools']:raise Unavailable('No supported MCP tools discovered')
        save(r);return view(r)

async def review(identifier,name,mode,project,fingerprint,repository=None):
    async with LOCK:
        r=load(identifier)
        if not r or package_endpoint(r['endpoint']) or _private_url(r['endpoint']) or mode not in ('off','read','approval'):raise Unavailable('Invalid MCP review')
        if mode=='off':
            r['reviews'].pop(name,None);save(r);return view(r)
        fresh=await discover(r)
        if load(identifier)!=r:raise Unavailable('MCP connector changed')
        t=next((t for t in fresh if t['name']==name and t['fingerprint']==fingerprint),None)
        if not t or t.get('v2_only') or mode=='read' and not t['read_allowed']:raise Unavailable('Tool changed or cannot run without approval')
        if repository is not None:raise Unavailable('Repository scope does not match tool')
        fixed={}
        r['tools']=fresh
        r['reviews'][name]={'mode':mode,'project':project,'fingerprint':fingerprint,'epoch':secrets.token_hex(32),'fixed':fixed}
        save(r);return view(r)

async def refresh(identifier):
    async with LOCK:
        r=load(identifier)
        if not r:raise Unavailable('MCP connector not found')
        fresh=await discover(r)
        current={t['name']:t['fingerprint'] for t in fresh}
        # Retire any stale review durably; a vanished tool cannot silently
        # resurrect a legacy permission if it later reappears.
        r['reviews']={k:v for k,v in r['reviews'].items() if current.get(k)==v['fingerprint']}
        r['tools']=fresh;save(r);return view(r)

async def disconnect(identifier):
    async with LOCK:
        p=path(identifier)
        if p is not None:p.unlink(missing_ok=True)

def reviewed(r,mode):
    if package_endpoint(r['endpoint']) or _private_url(r['endpoint']):return
    for t in r['tools']:
        if bridge_tool(t['name']) or t.get('v2_only') or secret_bearing(t,r['token']):continue
        review=r['reviews'].get(t['name'])
        if review and review['mode']==mode and review['fingerprint']==t['fingerprint'] and (mode!='read' or t['read_allowed']):
            yield t,review

def descriptors(r):
    for t,v in reviewed(r,'read'):
        fp=digest({'connection':r['epoch'],'endpoint':r['endpoint'],'tool':t['fingerprint'],'review':v['epoch']})
        yield {'key':f"mcp:{r['id']}:{t['name']}:{fp[:20]}",'digest':fp,'id':t['name'],'name':r['id']+': '+t['name'],'version':fp[:12],'runtime':'mcp_read','server_id':r['id'],'tool_name':t['name'],'description':t['description'],'parameters':t['parameters'],'access':'User-reviewed read tool; enable for this project','project_id':v['project'],'installed':True}

def servers():
    import mcp_registry as reg
    return {r['id']:reg.Server(r['id'],r['endpoint'],'',tuple(descriptors(r)),epoch=r['epoch'],direct=True) for r in records()}

def write_grants():
    from mcp_write import Grant
    out={}
    for r in records():
        for t,v in reviewed(r,'approval'):
            key='direct-'+digest({'id':r['id'],'name':t['name']})[:32]
            rev=digest({'connection':r['epoch'],'endpoint':r['endpoint'],'tool':t['fingerprint'],'review':v})
            out[key]=Grant(key,v['project'],r['endpoint'],t['fingerprint'],t['name'],t['description'],t['parameters'],v['fixed'],rev,r['token'],r['id'])
    return out

async def discover_reads(server):
    r=load(server.id)
    if not r or r['epoch']!=server.epoch:raise Unavailable('MCP connection changed')
    fresh=await discover(r)
    fingerprints={(t['name'],t['fingerprint']) for t in fresh if t['read_allowed']}
    if load(server.id)!=r:raise Unavailable('MCP connection changed')
    approved={t['name'] for t,v in reviewed(r,'read') if (t['name'],t['fingerprint']) in fingerprints}
    return [d for d in descriptors(r) if d['tool_name'] in approved]

async def check_write(grant):
    r=load(grant.direct_id)
    if not r or write_grants().get(grant.key)!=grant:raise Unavailable('Write review changed')
    fresh=await discover(r)
    if not any(t['name']==grant.tool_name and t['fingerprint']==grant.relay_policy for t in fresh) or write_grants().get(grant.key)!=grant:raise Unavailable('Write tool changed; review again')
