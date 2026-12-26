"""Authenticated project preferences, plugin catalog and immutable execution plans."""
import asyncio
import hashlib
import json
import re
import time
from contextlib import closing
from generation_budget import MAX_CONTEXT
from typing import Literal

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

import plugin_registry
import mcp_registry
import mcp_write
import mcp_connections
import mcp_direct
import mcp_transport
import github_tools
import agent_control
import task_planning
import tool_context
import memory_queue
import github_connection
import tool_routing
import runtime_catalog
import runtime_permissions
import source_contract
import repository_tasks
import conversation_context
import workspace_store as store


class Settings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    model: str = Field(default='',max_length=150)
    context: int = Field(default=4096,ge=2048,le=MAX_CONTEXT,strict=True)
    output_tokens: int = Field(default=1024,ge=1,strict=True)
    think: bool = False
    context_mode: Literal['strict','recent','summary'] = 'strict'
    memory_mode: Literal['auto','explicit','off'] = 'auto'
    file_ids: list[str] = Field(default_factory=list)
    plugins: list[str] = Field(default_factory=lambda:['files','web','python'])


class ProjectBody(BaseModel):
    name: str = Field(min_length=1,max_length=120)


class ProjectPatch(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str | None = Field(default=None,min_length=1,max_length=120)
    instructions: str | None = Field(default=None,max_length=20000)
    settings: dict | None = None


def prior_github_receipt(c, conversation_id):
    """Bounded, conversation-owned provenance; never assistant prose or tool instructions."""
    rows=c.execute("""SELECT m.id,m.role,m.content,e.evidence FROM messages m
        LEFT JOIN research_evidence e ON e.message_id=m.id
        WHERE m.conversation_id=? ORDER BY m.id DESC LIMIT 8""",
        (conversation_id,)).fetchall()
    failure=None
    for index,row in enumerate(rows):
        if row['role']!='assistant':continue
        try:
            ev=json.loads(row['evidence']) if row['evidence'] else {}
            task=ev.get('repository_task',{})
            ctl=ev.get('controller',{})
            if task.get('status')=='incomplete' or (ctl.get('status')=='incomplete' and 'github_read' in ctl.get('required',[])):
                failure={'status':'incomplete','task':task.get('task',{}),'repository':task.get('task',{}).get('repository'),
                         'failure_stage':task.get('failure_stage') or ('synthesis' if task.get('coverage',{}).get('sufficient') else 'retrieval' if 'coverage' in task else None)}
            for source in reversed(ev.get('sources',[])):
                if source.get('kind')!='github':continue
                operation=source.get('locator')
                if operation not in ('repositories','directory','file','issues','pulls','runs'):continue
                receipt=json.loads(source['text']);result=receipt.get('result')
                if not isinstance(result,dict) or receipt.get('error') or receipt.get('truncated') or result.get('error'):continue
                if operation=='repositories' and not isinstance(result.get('repositories'),list):continue
                if operation!='repositories' and not isinstance(result.get('repository'),str):continue
                prior={'message_id':row['id'],'operation':operation}
                if result.get('repository'):prior['repository']=result['repository']
                if task.get('task'):prior['task']=task['task']
                if failure:
                    prior.update({k:v for k,v in failure.items() if v})
                return prior
            if task.get('task',{}).get('repository'):
                return {'message_id':row['id'],'operation':'file','repository':task['task']['repository'],
                        'task':task['task'],'status':task.get('status'),**({'failure_stage':failure.get('failure_stage')} if failure else {})}
        except (ValueError,TypeError,KeyError,AttributeError):pass
        # Do not cross an unrelated user turn merely because older GitHub
        # evidence happens to exist in this conversation.
        previous=rows[index+1]['content'] if index+1<len(rows) and rows[index+1]['role']=='user' else ''
        if not repository_tasks.related(previous) and not tool_routing.github_followup(previous,'',True):break
    return failure

async def refresh_mcp(gateway_db, req):
    """No network I/O while a DB connection or transaction is held."""
    if getattr(req,'tool_mode','manual')!='auto' or tool_routing.NO_MCP.search(req.content):
        return
    with closing(gateway_db()) as c:
        project=store.project(c,req.project_id)
        if req.conversation_id:store.owns(c,'conversation',req.conversation_id,req.project_id)
        enabled=project['settings']['plugins']
    await mcp_registry.refresh_granted(enabled)


def freeze(c, req):
    # Only a current, explicit positive request with a named proposal can bind
    # literal arguments. Route on the instruction, not arbitrary file bytes.
    exact = mcp_write.exact_request_parts(req.content)
    literal = None
    if exact is not None:
        prefix, body = exact
        instruction = req.model_copy(update={'content':prefix})
        if tool_routing.write_proposal_requested(instruction):
            literal = exact
            req = instruction
    project = store.project(c,req.project_id)
    if req.conversation_id:
        store.owns(c,'conversation',req.conversation_id,req.project_id)
    enabled = project['settings']['plugins']
    custom = plugin_registry.resolve(c,[k for k in enabled if not mcp_registry.is_grant(k)])
    mcp_tools=mcp_registry.snapshot(enabled,project_id=project['id']) if getattr(req,'tool_mode','manual')=='auto' else []
    write_proposals=mcp_write.proposal_snapshot(project['id']) if getattr(req,'tool_mode','manual')=='auto' else []
    # Operator-owned project grants authorize proposal creation only. Never persist them as read plugin grants.
    offered_grants=[*enabled,*(p['key'] for p in write_proposals)]
    previous = ''
    prior = None
    if req.conversation_id and getattr(req,'tool_mode','manual') == 'auto':
        row = c.execute("SELECT content FROM messages WHERE conversation_id=? AND role='user' ORDER BY id DESC LIMIT 1",(req.conversation_id,)).fetchone()
        previous = row[0] if row else ''
        prior = prior_github_receipt(c,req.conversation_id)
    # Repository terminology is not an exclusive GitHub capability. If the
    # project offers a current authorized MCP tool, let native selection choose
    # among eligible providers unless GitHub was explicitly requested or the
    # user is continuing an evidenced GitHub task. No connector name matching.
    explicit_github=bool(getattr(req,'github',False) or
        (re.search(r'\bgithub\b',req.content,re.I) and not tool_routing.NO_GITHUB.search(req.content)))
    github_continuation=bool(prior and tool_routing.github_followup(req.content,previous,True))
    # Explicit MCP discussion or invocation is not a GitHub follow-up, even
    # when a prior read succeeded. Do not force GitHub for a missing connector.
    mcp_requested=bool(re.search(r'\bmcp\b',req.content,re.I) and not tool_routing.NO_MCP.search(req.content))
    infer_repository_github=explicit_github or not (mcp_requested or
        ((mcp_tools or write_proposals) and not tool_routing.NO_MCP.search(req.content) and not github_continuation))
    task=repository_tasks.task(req.content,prior,github_tools.allowed(project['id'])) if getattr(req,'tool_mode','manual')=='auto' and infer_repository_github else None
    diagnostic=bool(task and task['kind']=='diagnostic')
    if getattr(req,'tool_mode','manual')=='auto' and infer_repository_github and 'github' not in enabled and not diagnostic:
        if task or tool_routing.github_intent(req.content) or tool_routing.github_followup(req.content,previous,bool(prior)):
            raise HTTPException(403,'GitHub is disabled in this project. Enable it in workspace Plugins to retrieve repository data.')
    routing = tool_routing.route(req, enabled, previous, prior_github=bool(prior),infer_repository_github=infer_repository_github)
    if diagnostic:
        routing['github']=False
        routing['repository_diagnostic']={'prior':prior,'enabled':'github' in enabled,
            'configured':'github' in enabled and github_tools.configured(project['id'])}
    elif task:
        routing['github']=True
        routing['repository_task']=task
        routing['repository_synthesis']=repository_tasks.SYNTHESIS_VERSION
        routing['reasons'].append('Contextual repository evidence contract: '+task['kind'])
        if prior:
            routing['github_followup']=True
    if literal is not None:
        try:
            write_proposals=mcp_write.bind_exact_proposal(project['id'],*literal,write_proposals)
        except mcp_write.Denied as error:
            raise HTTPException(422,str(error)) from None
    candidates=tool_routing.semantic_candidates(req,offered_grants,routing,custom,mcp_tools,write_proposals)
    write_proposals=[p for p in write_proposals if mcp_write.proposal_alias(p) in candidates]
    mcp_tools=[t for t in mcp_tools if mcp_registry.alias(t) in candidates]
    # A proposal is an authenticated pending record, not a read invocation.
    # Keep its evidence requirement separate from the MCP read receipt gate.
    if tool_routing.write_proposal_requested(req):
        routing['write_proposal_requested']=True
    if routing['mode']=='auto' and not tool_routing.NO_MCP.search(req.content) and (mcp_requested or any(mcp_registry.is_grant(k) for k in enabled)):
        routing['mcp_availability']=mcp_registry.availability(enabled)
        routing['mcp_requested']=mcp_requested
        # Evidence requirement for explicit invocation requests, not selection
        # of a particular tool. Explanations/configuration questions stay optional.
        routing['mcp_execution_requested']=bool(mcp_requested and not explicit_github and not routing.get('write_proposal_requested')
            and re.search(r'\b(?:call(?:ing)?|invoke|invoking|test(?:ing)?|execute)\b[^.!?]{0,100}\bmcp\b',req.content,re.I)
            and not re.match(r'^\s*(?:how|what|why|explain|describe)\b',req.content,re.I))
    req = tool_routing.effective(req, {'routing':routing})
    if routing['mode']=='off':custom=[]
    if req.web_search and 'web' not in enabled:
        raise HTTPException(403,'Web search is disabled in this project')
    if req.file_ids and 'files' not in enabled:
        raise HTTPException(403,'Files are disabled in this project')
    if req.python and 'python' not in enabled and not custom:
        raise HTTPException(403,'No Python tool is enabled in this project')
    github_repos=[]
    if routing.get('github',getattr(req,'github',False)) and routing['mode']!='off':
        if 'github' not in enabled:raise HTTPException(403,'GitHub is disabled in this project')
        if not github_tools.configured(project['id']):raise HTTPException(409,'Connect GitHub and select repositories in workspace Plugins first.')
        github_repos=github_tools.allowed(project['id'])
        if not github_repos:raise HTTPException(409,'No GitHub repositories are authorized for this project.')
        if task and not diagnostic and task.get('repository') and task['repository'] not in github_repos:
            raise HTTPException(403,'The referenced repository is no longer authorized for this project.')
        if routing.get('github_followup') and prior:
            routing['github_continuity']=prior
    elif 'github_read' in candidates:
        if github_tools.configured(project['id']):github_repos=github_tools.allowed(project['id'])
        if not github_repos:candidates.remove('github_read')
    import research_store
    # Validate aggregate input/extracted memory policy before freezing or materializing file bytes.
    metadata=[];extracted=0;input_bytes=0
    for identifier in dict.fromkeys(req.file_ids):
        store.owns(c,'file',identifier,req.project_id)
        row=c.execute('SELECT id,size,length(CAST(chunks AS BLOB)) AS extracted FROM research_files WHERE id=?',(identifier,)).fetchone()
        extracted+=row['extracted'];input_bytes+=row['size']
        metadata.append(identifier)
    import os
    if extracted>research_store.MAX_RETRIEVAL or (req.python and input_bytes>int(os.getenv('CREW_PYTHON_INPUT_BYTES',32*1024*1024))):
        raise HTTPException(413,'Selected files exceed server retrieval or Python input resources')
    if 'run_python' in candidates and input_bytes>int(os.getenv('CREW_PYTHON_INPUT_BYTES',32*1024*1024)):
        candidates.remove('run_python')
    if candidates:
        routing['semantic_candidates']=candidates
        routing['reasons'].append('Model may select authorized optional tools: '+', '.join(candidates))
    files=[]
    for identifier in dict.fromkeys(req.file_ids):
        store.owns(c,'file',identifier,req.project_id)
        row=c.execute('SELECT name,size,data FROM research_files WHERE id=?',(identifier,)).fetchone()
        files.append({'id':identifier,'name':row['name'],'size':row['size'],
                      'sha256':hashlib.sha256(row['data']).hexdigest()})
    working=conversation_context.snapshot(c,req.conversation_id,offered_grants,github_repos) if routing.get('selection_policy')=='native-context-v2' else None
    return {'project_id':project['id'],'project_name':project['name'],'instructions':project['instructions'],
            'enabled':[*enabled,*(p['key'] for p in write_proposals)],'plugins':custom,'write_proposals':write_proposals,'write_scope':[p['key'] for p in write_proposals],'mcp_tools':mcp_tools,'mcp_scope':[t['key'] for t in mcp_tools],'files':files,'memory_mode':project['settings']['memory_mode'],'routing':routing,'working_memory':working,'github_repos':github_repos,'tool_runtime':runtime_catalog.VERSION,'permission_contract':runtime_permissions.VERSION,'source_contract':source_contract.VERSION,'agent_controller':agent_control.VERSION,'github_recovery':agent_control.GITHUB_RECOVERY_VERSION,'task_planning':task_planning.VERSION,'tool_context':tool_context.VERSION,'memory_queue':memory_queue.VERSION}


def install(app,gateway):
    protected=[Depends(gateway['auth'])]

    @app.get('/api/projects',dependencies=protected)
    async def projects():
        with closing(gateway['db']()) as c:
            return [store.project(c,r[0]) for r in c.execute("SELECT id FROM projects ORDER BY (id='personal') DESC,updated DESC,id")]

    @app.post('/api/projects',dependencies=protected)
    async def create(req:ProjectBody):
        name=req.name.strip()
        if not name:raise HTTPException(422,'Project name cannot be empty')
        with closing(gateway['db']()) as c,c:return store.create(c,name)

    @app.patch('/api/projects/{identifier}',dependencies=protected)
    async def update(identifier:str,req:ProjectPatch):
        with closing(gateway['db']()) as c,c:
            current=store.project(c,identifier)
            name=current['name'] if req.name is None else req.name.strip()
            if not name:raise HTTPException(422,'Project name cannot be empty')
            settings=current['settings']
            if req.settings is not None:
                try:
                    settings=Settings.model_validate({**settings,**req.settings}).model_dump()
                    if settings['output_tokens']>=settings['context']:raise ValueError('Output must be smaller than context')
                    grants=settings['plugins']
                    if len(grants)!=len(set(grants)):raise ValueError('Duplicate plugin grants')
                    mcp_registry.check_selection(grants,current['settings']['plugins'],project_id=identifier)
                    plugin_registry.resolve(c,[k for k in grants if not mcp_registry.is_grant(k)])
                except ValueError as error:raise HTTPException(422,str(error)) from None
                for fid in settings['file_ids']:store.owns(c,'file',fid,identifier)
            if settings.get('memory_mode')!=current['settings'].get('memory_mode'):
                c.execute('INSERT OR IGNORE INTO memory_versions(project_id) VALUES (?)',(identifier,))
                c.execute('UPDATE memory_versions SET revision=revision+1 WHERE project_id=?',(identifier,))
            c.execute('UPDATE projects SET name=?,instructions=?,settings=?,updated=? WHERE id=?',
                      (name,current['instructions'] if req.instructions is None else req.instructions,json.dumps(settings),time.time(),identifier))
            return store.project(c,identifier)

    @app.delete('/api/projects/{identifier}',dependencies=protected)
    async def delete(identifier:str):
        if identifier=='personal':raise HTTPException(409,'Personal is the default workspace. Delete its files and chats individually.')
        # A durable terminal result can become visible before its background
        # graph releases the inference entry/checkpointer. Let only those known
        # terminal workers finish; never wait for or delete active work.
        with closing(gateway['db']()) as c:
            store.project(c,identifier)
            terminal={'analysis-'+r[0] for r in c.execute(
                "SELECT id FROM analysis_runs WHERE project_id=? AND state IN ('completed','failed','cancelled','interrupted')",(identifier,))}
        settling=[entry['task'] for entry in gateway['chat_requests'].values()
                  if entry.get('kind')=='analysis' and entry.get('id') in terminal
                  and store.key(entry.get('project_id'))==identifier
                  and isinstance(entry.get('task'),asyncio.Task) and not entry['task'].done()]
        if settling:await asyncio.wait(settling,timeout=2)
        # Recheck live work in the deletion transaction, including requests
        # that arrived while settling. Timeout remains the existing 409 path.
        with closing(gateway['db']()) as c,c:
            store.project(c,identifier)
            active=c.execute("SELECT 1 FROM analysis_runs WHERE project_id=? AND state IN ('queued','running','awaiting_approval')",(identifier,)).fetchone()
            foreground=any(store.key(x.get('project_id'))==identifier for x in gateway['chat_requests'].values())
            if active or foreground:raise HTTPException(409,'Cancel this project’s queued/running work before deleting it')
            run_ids=[r[0] for r in c.execute('SELECT id FROM analysis_runs WHERE project_id=?',(identifier,))]
            c.execute('DELETE FROM conversations WHERE id IN (SELECT conversation_id FROM project_conversations WHERE project_id=?)',(identifier,))
            c.execute('DELETE FROM research_files WHERE id IN (SELECT file_id FROM project_files WHERE project_id=?)',(identifier,))
            c.execute('DELETE FROM projects WHERE id=?',(identifier,))
        await github_connection.disconnect(identifier)
        await gateway['app'].state.analysis_runs.purge(run_ids)
        from fastapi.responses import Response
        return Response(status_code=204)

    @app.get('/api/plugins/example',dependencies=protected)
    async def example():
        return json.loads((gateway['ROOT']/'examples'/'forecast-baseline.json').read_text())

    @app.get('/api/plugins',dependencies=protected)
    async def plugins(project_id: str | None = None):
        with closing(gateway['db']()) as c:
            project=store.project(c,project_id)
            enabled=project['settings']['plugins']
        await mcp_registry.refresh_granted(enabled)
        with closing(gateway['db']()) as c:
            return [{**b,'key':b['id'],'installed':True,'runtime':'builtin'} for b in plugin_registry.BUILTINS]+[
                plugin_registry.descriptor(r) for r in c.execute('SELECT * FROM tool_plugins WHERE installed=1 ORDER BY id,version')]+mcp_registry.snapshot(project_id=project['id'])

    def direct_origin(request):
        expected=gateway.get('ORIGIN') or str(request.base_url).rstrip('/')
        if request.headers.get('origin')!=expected:raise HTTPException(403,'MCP connector changes require same-origin access')

    @app.get('/api/mcp/direct',dependencies=protected)
    async def direct_list():
        return [mcp_direct.view(r) for r in mcp_direct.records()]

    @app.post('/api/mcp/direct',dependencies=protected)
    async def direct_connect(request:Request):
        direct_origin(request)
        body=await mcp_write.read_body(request,{'endpoint','token'})
        try:return await mcp_direct.connect(body['endpoint'],body['token'])
        except (mcp_direct.Unavailable,mcp_connections.ConnectionError,OSError):raise HTTPException(422,'MCP connection failed; check endpoint, authentication and supported tools') from None

    @app.post('/api/mcp/direct/package',dependencies=protected)
    async def direct_connect_package(request:Request):
        direct_origin(request)
        body=await mcp_write.read_body(request,{'config'})
        try:
            from engine_v2.package_worker import PackageUnavailable
        except ImportError:raise HTTPException(409,'Supported package worker is unavailable on this service') from None
        try:
            # Validate shape and provisioning before discovery; never run or
            # install an arbitrary command inside the CREW AI process.
            return await mcp_direct.connect_config(body['config'])
        except PackageUnavailable as exc:
            # The package adapter guarantees these messages are fixed and redacted.
            raise HTTPException(409,str(exc)) from None
        except (mcp_direct.Unavailable,mcp_connections.ConnectionError,OSError,ValueError):
            raise HTTPException(422,'MCP package configuration or discovery failed') from None

    @app.post('/api/mcp/direct/{identifier}/review',dependencies=protected)
    async def direct_review(identifier:str,request:Request):
        direct_origin(request)
        body=await mcp_write.read_body(request,{'name','mode','project_id','fingerprint','repository'})
        if not all(isinstance(body[k],str) for k in ('name','mode','project_id','fingerprint')) or (body['repository'] is not None and not isinstance(body['repository'],str)):
            raise HTTPException(422,'Invalid tool review')
        with closing(gateway['db']()) as c:
            project_id=store.project(c,body['project_id'])['id']
        try:
            result=await mcp_direct.review(identifier,body['name'],body['mode'],project_id,body['fingerprint'],body['repository'])
            mcp_registry._CACHE.pop(identifier,None)
            if body['mode']=='read':await mcp_registry.discover(identifier)
            return result
        except (mcp_direct.Unavailable,mcp_registry.McpUnavailable,mcp_connections.ConnectionError,OSError):raise HTTPException(422,'MCP tool review failed or its schema changed; refresh and review again') from None

    @app.post('/api/mcp/direct/{identifier}/refresh',dependencies=protected)
    async def direct_refresh(identifier:str,request:Request):
        direct_origin(request)
        try:
            result=await mcp_direct.refresh(identifier)
            mcp_registry._CACHE.pop(identifier,None)
            return result
        except (mcp_direct.Unavailable,mcp_registry.McpUnavailable,mcp_connections.ConnectionError,OSError):raise HTTPException(422,'MCP discovery failed') from None

    @app.delete('/api/mcp/direct/{identifier}',dependencies=protected)
    async def direct_disconnect(identifier:str,request:Request):
        direct_origin(request)
        try:
            await mcp_direct.disconnect(identifier)
            mcp_registry._CACHE.pop(identifier,None)
            return {'disconnected':True}
        except (mcp_direct.Unavailable,mcp_connections.ConnectionError,OSError):raise HTTPException(422,'MCP disconnect failed') from None

    @app.get('/api/mcp/connections',dependencies=protected)
    async def mcp_connections_status():
        try:return mcp_registry.connections()
        except mcp_registry.McpUnavailable:raise HTTPException(503,'MCP connection catalog or storage unavailable') from None

    @app.post('/api/mcp/connections/{server_id}/connect',dependencies=protected)
    async def mcp_connect(server_id:str,request:Request):
        # Parse manually so validation responses never echo supplied credentials.
        try:
            if mcp_registry.managed_server(server_id) is None:raise HTTPException(404,'MCP connector is not operator approved')
        except mcp_registry.McpUnavailable:raise HTTPException(503,'MCP connection catalog unavailable') from None
        data=bytearray()
        try:
            async for part in request.stream():
                if len(data)+len(part)>8192:raise ValueError()
                data.extend(part)
            body=mcp_transport.strict_json(data)
            if not isinstance(body,dict) or set(body)!={'token'} or not mcp_connections.valid_token(body['token']):
                raise ValueError()
        except (ValueError,TypeError,KeyError,UnicodeError,RecursionError):
            raise HTTPException(422,'Supply only a valid MCP bearer credential') from None
        try:return await mcp_registry.connect(server_id,body['token'])
        except mcp_registry.McpUnavailable:raise HTTPException(503,'MCP connection failed; check credential and reviewed schemas') from None

    @app.delete('/api/mcp/connections/{server_id}',dependencies=protected)
    async def mcp_disconnect(server_id:str):
        try:
            if mcp_registry.managed_server(server_id) is None:raise HTTPException(404,'MCP connector is not operator approved')
            return await mcp_registry.disconnect(server_id)
        except mcp_registry.McpUnavailable:raise HTTPException(503,'MCP connection catalog or storage unavailable') from None

    @app.get('/api/mcp/servers',dependencies=protected)
    async def mcp_servers():
        try:return mcp_registry.servers()
        except mcp_registry.McpUnavailable as error:raise HTTPException(503,str(error)) from None

    @app.post('/api/mcp/servers/{server_id}/discover',dependencies=protected)
    async def mcp_discover(server_id:str):
        try:return await mcp_registry.discover(server_id)
        except mcp_registry.McpUnavailable as error:raise HTTPException(503,str(error)) from None

    @app.post('/api/plugins',dependencies=protected)
    async def add_plugin(req:plugin_registry.Manifest):
        try:
            with closing(gateway['db']()) as c,c:return plugin_registry.install(c,req.model_dump())
        except ValueError as error:raise HTTPException(422,str(error)) from None

    @app.delete('/api/plugins/{identifier}/{version}',dependencies=protected)
    async def uninstall(identifier:str,version:str):
        key=identifier+'@'+version
        with closing(gateway['db']()) as c,c:
            if not c.execute('SELECT 1 FROM tool_plugins WHERE id=? AND version=? AND installed=1',(identifier,version)).fetchone():
                raise HTTPException(404,'Plugin version not installed')
            c.execute('UPDATE tool_plugins SET installed=0 WHERE id=? AND version=?',(identifier,version))
            for row in c.execute('SELECT id,settings FROM projects').fetchall():
                settings=json.loads(row['settings'])
                if key in settings.get('plugins',[]):
                    settings['plugins'].remove(key)
                    c.execute('UPDATE projects SET settings=?,updated=? WHERE id=?',(json.dumps(settings),time.time(),row['id']))
        return {'uninstalled':key,'existing_runs':'retain their frozen versions; cancel them to stop queued or running work'}
