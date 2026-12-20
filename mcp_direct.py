"""Direct, user-reviewed Streamable HTTP MCP connectors. No relay per connector.

Only public HTTPS destinations and the existing private CREW Bridge are allowed.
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
VERSIONS=('2025-11-25','2025-06-18','2025-03-26',transport.PROTOCOL)
# Only reviewed non-mutating Bridge operations may run without an exact
# approval. This is a risk classification, not a discovery allowlist.
BRIDGE_READ={
    'crew_repo_status','crew_read_file','crew_diff','crew_check_status','crew_verify_file_scoped',
    'crew_production_health','crew_ops_capabilities','crew_release_preflight','crew_deploy_plan',
    'crew_deploy_status','crew_db_query','crew_vps_exec','crew_vps_terminal_capabilities',
    'crew_vps_job_status','crew_release_capabilities','crew_release_plan','crew_release_status',
    'crew_auto_release_status','crew_maint_capabilities','crew_maint_dashboard','crew_maint_assets',
    'crew_maint_incidents','crew_maint_status','crew_maint_plan_asset_repair','crew_maint_plan_restart',
    'crew_maint_code_release_plan','wedding_db_report','wedding_release_capabilities',
    'wedding_release_plan','wedding_release_status','rea_bridge_capabilities','rea_bridge_status',
    'rea_vault_list','rea_vault_info','rea_vault_upload_status','rea_lab_capabilities',
    'rea_web_compare','rea_lab_status','rea_lab_search','rea_lab_report','rea_lab_list',
    'rea_lab_summary','rea_lab_index_status','rea_lab_index_search','rea_lab_graph',
    'rea_lab_investigate','rea_lab_source',
}
BRIDGE_MAX_ARGS=1024*1024
BRIDGE_MAX_RESPONSE=2*1024*1024
BRIDGE_WRITE={'crew_create_branch','crew_write_file','crew_apply_patch','crew_start_check','crew_commit_and_push','crew_open_draft_pr'}
REPOSITORIES=('crew_games','crew-dev-bridge','wedding','career-intelligence','bolt-ai')
ID=re.compile(r'direct-[0-9a-f]{16}')
NAME=re.compile(r'[A-Za-z0-9_.-]{1,80}')
MAX_RECORD=524288
LOCK=asyncio.Lock()

class Unavailable(ValueError):pass

def digest(v):
    import mcp_registry
    return mcp_registry.digest(v)

def endpoint(value):
    if value==LOCAL:return value
    if not isinstance(value,str) or not value.isascii() or len(value)>2048:raise Unavailable('Invalid MCP endpoint')
    try:p=urlsplit(value)
    except ValueError:raise Unavailable('Invalid MCP endpoint') from None
    host=p.hostname
    if (p.scheme!='https' or not host or p.netloc!=host or not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*',host)
            or not re.fullmatch(r'/[A-Za-z0-9_./~-]+',p.path) or any(x in ('.','..') for x in p.path.split('/'))
            or p.query or p.fragment or value!='https://'+host+p.path):
        raise Unavailable('Use a public HTTPS MCP endpoint or the built-in local Development Bridge')
    return value

async def target(value):
    value=endpoint(value)
    if value==LOCAL:return value,None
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
        if len(data)>(BRIDGE_MAX_ARGS+4096 if self.url==LOCAL else 65536):raise Unavailable('MCP request too large')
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
                        if len(raw)>(BRIDGE_MAX_RESPONSE if self.url==LOCAL else transport.MAX_RESPONSE):raise ValueError()
                    reply=transport.strict_json(raw)
                elif content=='text/event-stream':
                    # Parse bounded SSE until our JSON-RPC response, ignoring
                    # notifications. Never process a server request or follow a URL.
                    event=[]; pending=b''; seen=0; reply=None
                    async for chunk in r.aiter_bytes():
                        seen+=len(chunk)
                        if seen>(BRIDGE_MAX_RESPONSE if self.url==LOCAL else transport.MAX_RESPONSE):raise ValueError()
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
        result=await self.exchange('initialize',{'protocolVersion':VERSIONS[0],'capabilities':{},'clientInfo':{'name':'CREW AI','version':'0.15'}})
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

async def request(record,method,params,*,expected=None):
    if method=='tools/call' and (not isinstance(expected,str) or not re.fullmatch('[0-9a-f]{64}',expected)):
        raise Unavailable('An exact reviewed tool contract is required')
    url,hostname=await target(record['endpoint'])
    try:
        async with asyncio.timeout(150 if url==LOCAL and method=='tools/call' else 35):
            async with httpx.AsyncClient(timeout=120 if url==LOCAL and method=='tools/call' else 8,trust_env=False,follow_redirects=False) as c:
                s=Session(c,url,hostname,record['token'])
                await s.initialize()
                try:
                    if method=='tools/list' or expected is not None:
                        items=[];cursor=None;seen=set()
                        for _ in range(8):
                            page=await s.exchange('tools/list',{} if cursor is None else {'cursor':cursor})
                            tools=page.get('tools')
                            if not isinstance(tools,list) or len(tools)+len(items)>256:raise Unavailable('MCP tool catalog exceeds supported size')
                            for t in tools:
                                if not isinstance(t,dict) or not isinstance(t.get('name'),str) or t['name'] in seen:raise Unavailable('Invalid or duplicate MCP tool')
                                seen.add(t['name']);items.append(t)
                            cursor=page.get('nextCursor')
                            if cursor is None:break
                            if not isinstance(cursor,str) or not 0<len(cursor)<=512:raise Unavailable('Invalid MCP cursor')
                        else:raise Unavailable('MCP tool catalog exceeds supported size')
                        if method=='tools/list':return {'tools':items}
                        # Verify the exact reviewed contract again within the same
                        # negotiated session immediately before dispatch.
                        target_tool=next((normalized(t,record['endpoint']==LOCAL) for t in items if t['name']==params['name']),None)
                        if not target_tool or target_tool['fingerprint']!=expected:raise Unavailable('MCP tool contract changed')
                        if load(record['id'])!=record:raise Unavailable('MCP permission changed during discovery')
                    if method!='tools/call':raise Unavailable('Unsupported MCP method')
                    return await s.exchange(method,params)
                finally:await s.close()
    except (TimeoutError,httpx.HTTPError):raise Unavailable('MCP request timed out or failed') from None

def bridge_property(value):
    """Normalize the Bridge's primitive, array and nullable FastMCP schemas.
    An untyped array item accepts JSON values (e.g. bound SQL parameters).
    The Bridge remains the authority on operation and repository validation.
    """
    if not isinstance(value,dict) or set(value)-{'type','title','description','default','enum','anyOf','items'}:
        raise ValueError('Unsupported Bridge parameter')
    out={k:v for k,v in value.items() if k in ('type','description','enum')}
    if 'description' in out and (not isinstance(out['description'],str) or len(out['description'])>1000):
        raise ValueError('Invalid description')
    if 'anyOf' in value:
        if 'type' in value or not isinstance(value['anyOf'],list) or not value['anyOf']:
            raise ValueError('Invalid union')
        out['anyOf']=[bridge_property(x) for x in value['anyOf']]
    elif value.get('type')=='array':
        out['items']=bridge_property(value.get('items',{}))
    elif value.get('type') not in ('string','integer','number','boolean','null') and value:
        raise ValueError('Unsupported Bridge parameter type')
    if 'enum' in out and (not isinstance(out['enum'],list) or not out['enum']):
        raise ValueError('Invalid enum')
    return out


def bridge_value(schema,value):
    if 'enum' in schema and value not in schema['enum']:return False
    if 'anyOf' in schema:return any(bridge_value(s,value) for s in schema['anyOf'])
    kind=schema.get('type')
    if kind is None:return True  # JSON-only input; canonical encoding rejects non-JSON values.
    if kind=='array':return isinstance(value,list) and all(bridge_value(schema['items'],x) for x in value)
    if kind=='null':return value is None
    try:
        plugin_registry.validate_arguments({'type':'object','properties':{'v':{'type':kind}}},{'v':value})
        return True
    except ValueError:return False


def validate_bridge_arguments(schema,args):
    props=schema['properties']
    if not isinstance(args,dict) or set(args)-set(props) or set(schema.get('required',[]))-set(args):
        raise ValueError('Bridge arguments do not match schema')
    if not all(bridge_value(props[k],v) for k,v in args.items()):
        raise ValueError('Invalid Bridge parameter')
    # Also reject nonfinite values, non-JSON data and excessive nesting.
    json.dumps(args,allow_nan=False)


def normalized(t,local):
    name=t['name']
    if not NAME.fullmatch(name):return None
    # Discover every supported tool on the specifically trusted local Bridge.
    # Unknown operations default to approval, regardless of remote hints.
    if not local and name.startswith('crew_') and name not in {'crew_repo_status','crew_read_file','crew_diff','crew_check_status'}|BRIDGE_WRITE:return None
    annotations=t.get('annotations',{})
    if not isinstance(annotations,dict):return None
    read=(name in BRIDGE_READ if local else annotations.get('readOnlyHint') is True)
    if annotations.get('destructiveHint') is True or annotations.get('readOnlyHint') is False:read=False
    if name in BRIDGE_WRITE:read=False
    raw=t.get('inputSchema')
    if not isinstance(raw,dict) or set(raw)-{'type','properties','required','additionalProperties','title','description'} or raw.get('type')!='object' or raw.get('additionalProperties',False) is not False or not isinstance(raw.get('properties'),dict):return None
    try:
        props={}
        for k,v in raw['properties'].items():
            if not isinstance(k,str) or not re.fullmatch('[a-zA-Z_][a-zA-Z0-9_]{0,63}',k):return None
            if local:props[k]=bridge_property(v)
            else:
                if not isinstance(v,dict) or set(v)-{'type','title','description','default','enum'}:return None
                props[k]={a:b for a,b in v.items() if a in ('type','description','enum')}
        required=raw.get('required',[])
        if not isinstance(required,list) or any(not isinstance(k,str) or k not in props for k in required):return None
        # Always make the target explicit for source operations, never default to crew_games.
        if (local or name.startswith('crew_')) and 'repository' in props and 'repository' not in required:
            required=[*required,'repository']
        schema={'type':'object','properties':props,'required':required,'additionalProperties':False}
        if not local:plugin_registry.validate_schema(schema)
        if len(json.dumps(schema,ensure_ascii=False).encode())>8192:return None
        desc=t.get('description') or name
        if not isinstance(desc,str):return None
        return {'name':name,'description':desc[:512],'parameters':schema,'read_allowed':read,'fingerprint':digest({'name':name,'schema':raw,'description':desc,'annotations':annotations})}
    except (ValueError,TypeError,OverflowError,RecursionError):return None

async def discover(record):
    page=await request(record,'tools/list',{})
    tools=[]
    for t in page['tools']:
        # A malicious/buggy server must not echo its credential into UI or model.
        if record['token'] and record['token'] in json.dumps(t,ensure_ascii=False):continue
        n=normalized(t,record['endpoint']==LOCAL)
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
        if not (mcp_connections.valid_token(r['token']) or r['endpoint']==LOCAL and r['token']==''):raise ValueError()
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
    return {'id':r['id'],'endpoint':r['endpoint'],'tools':[{**t,'review':v if (v:=r['reviews'].get(t['name'])) and v['fingerprint']==t['fingerprint'] else None} for t in r['tools']]}

async def connect(url,token):
    url=endpoint(url)
    if not (mcp_connections.valid_token(token) or url==LOCAL and token==''):raise Unavailable('Supply an MCP bearer credential')
    async with LOCK:
        if len(records())>=8:raise Unavailable('Disconnect an existing MCP server before adding another')
        if any(r['endpoint']==url for r in records()):raise Unavailable('This MCP server is already connected')
        r={'id':'direct-'+secrets.token_hex(8),'endpoint':url,'token':token,'epoch':secrets.token_hex(32),'tools':[],'reviews':{}}
        r['tools']=await discover(r)
        if not r['tools']:raise Unavailable('No supported MCP tools discovered')
        save(r);return view(r)

async def review(identifier,name,mode,project,fingerprint,repository=None):
    async with LOCK:
        r=load(identifier)
        if not r or mode not in ('off','read','approval'):raise Unavailable('Invalid MCP review')
        if mode=='off':
            r['reviews'].pop(name,None);save(r);return view(r)
        fresh=await discover(r)
        if load(identifier)!=r:raise Unavailable('MCP connector changed')
        t=next((t for t in fresh if t['name']==name and t['fingerprint']==fingerprint),None)
        if not t or mode=='read' and not t['read_allowed']:raise Unavailable('Tool changed or cannot run without approval')
        fixed={}
        if mode=='approval' and (r['endpoint']==LOCAL or name.startswith('crew_')) and 'repository' in t['parameters']['properties']:
            if r['endpoint']==LOCAL and repository is None:
                # The exact proposal must specify its repository; the Bridge
                # itself enforces the current authorized repository inventory.
                fixed={}
            else:
                if r['endpoint']==LOCAL:
                    if not isinstance(repository,str) or not repository.strip() or len(repository)>120:raise Unavailable('Invalid repository')
                elif repository not in REPOSITORIES:raise Unavailable('Select an authorized development repository')
                fixed={'repository':repository}
        elif repository is not None:raise Unavailable('Repository scope does not match tool')
        r['tools']=fresh
        r['reviews'][name]={'mode':mode,'project':project,'fingerprint':fingerprint,'epoch':secrets.token_hex(32),'fixed':fixed}
        save(r);return view(r)

async def review_bridge(identifier,project,enable_reads):
    """Explicit single-project bulk review, no tool dispatch.
    Existing reviews for other projects are never moved or revoked.
    """
    async with LOCK:
        r=load(identifier)
        if not r or r['endpoint']!=LOCAL:raise Unavailable('Not the private Development Bridge')
        if any(v['project']!=project for v in r['reviews'].values()):
            raise Unavailable('Bridge reviews belong to another project')
        fresh=await discover(r)
        if load(identifier)!=r or {(t['name'],t['fingerprint']) for t in fresh}!={(t['name'],t['fingerprint']) for t in r['tools']}:
            raise Unavailable('Bridge catalog changed; refresh and review it')
        old=r
        reviews={}
        for t in fresh:
            v={'mode':'read' if t['read_allowed'] else 'approval','project':project,'fingerprint':t['fingerprint'],'fixed':{}}
            prior=r['reviews'].get(t['name'],{})
            v['epoch']=prior['epoch'] if all(prior.get(k)==x for k,x in v.items()) else secrets.token_hex(32)
            reviews[t['name']]=v
        r={**r,'tools':fresh,'reviews':reviews}
        save(r)
        try:enable_reads([t['key'] for t in descriptors(r)])
        except BaseException:
            save(old)
            raise
        return view(r)


async def refresh(identifier):
    async with LOCK:
        r=load(identifier)
        if not r:raise Unavailable('MCP connector not found')
        r['tools']=await discover(r);save(r);return view(r)

async def disconnect(identifier):
    async with LOCK:
        p=path(identifier)
        if p is not None:p.unlink(missing_ok=True)

def reviewed(r,mode):
    for t in r['tools']:
        review=r['reviews'].get(t['name'])
        if review and review['mode']==mode and review['fingerprint']==t['fingerprint'] and (mode!='read' or t['read_allowed']):
            yield t,review

def descriptors(r):
    for t,v in reviewed(r,'read'):
        fp=digest({'connection':r['epoch'],'endpoint':r['endpoint'],'tool':t['fingerprint'],'review':v['epoch']})
        yield {'key':f"mcp:{r['id']}:{t['name']}:{fp[:20]}",'digest':fp,'id':t['name'],'name':r['id']+': '+t['name'],'version':fp[:12],'runtime':'mcp_read','server_id':r['id'],'tool_name':t['name'],'description':t['description'],'parameters':t['parameters'],'access':'User-reviewed read tool; enable for this project','installed':True}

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
