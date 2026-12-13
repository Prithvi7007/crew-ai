"""Authenticated project preferences, plugin catalog and immutable execution plans."""
import hashlib
import json
import time
from contextlib import closing
from generation_budget import MAX_CONTEXT
from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

import plugin_registry
import github_tools
import github_connection
import tool_routing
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


def freeze(c, req):
    project = store.project(c,req.project_id)
    if req.conversation_id:
        store.owns(c,'conversation',req.conversation_id,req.project_id)
    enabled = project['settings']['plugins']
    custom = plugin_registry.resolve(c,enabled)
    previous = ''
    github_context = False
    repositories = []
    if 'github' in enabled and getattr(req,'tool_mode','manual') == 'auto':
        repositories = github_tools.allowed(project['id'])
    if req.conversation_id and getattr(req,'tool_mode','manual') == 'auto':
        row = c.execute("SELECT content FROM messages WHERE conversation_id=? AND role='user' ORDER BY id DESC LIMIT 1",(req.conversation_id,)).fetchone()
        previous = row[0] if row else ''
        # Only the last turn's server-frozen grant carries tool context forward.
        # Assistant text and repository excerpts are not routing instructions.
        row = None
        if 'github' in enabled:
            # Extract only routing metadata, not potentially large saved artifacts.
            row = c.execute('''SELECT
                CASE WHEN json_valid(e.evidence) THEN json_type(e.evidence,'$.plan.routing.github') END,
                CASE WHEN json_valid(e.evidence) THEN json_extract(e.evidence,'$.plan.github_repos') END
                FROM messages m LEFT JOIN research_evidence e ON e.message_id=m.id
                WHERE m.conversation_id=? AND m.role='assistant' ORDER BY m.id DESC LIMIT 1''',
                (req.conversation_id,)).fetchone()
        if row and row[0] == 'true':
            github_context = True
            try:
                prior_repos = json.loads(row[1] or '[]')
                if isinstance(prior_repos,list):
                    # Old names identify intent only; the grant below is always current.
                    repositories = repositories + prior_repos[:50]
            except (ValueError,TypeError):
                pass
    routing = tool_routing.route(req, enabled, previous, repositories=repositories, github_context=github_context)
    req = tool_routing.effective(req, {'routing':routing})
    if routing['auto_python'] or routing['mode']=='off':custom=[]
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
    files=[]
    for identifier in dict.fromkeys(req.file_ids):
        store.owns(c,'file',identifier,req.project_id)
        row=c.execute('SELECT name,size,data FROM research_files WHERE id=?',(identifier,)).fetchone()
        files.append({'id':identifier,'name':row['name'],'size':row['size'],
                      'sha256':hashlib.sha256(row['data']).hexdigest()})
    return {'project_id':project['id'],'project_name':project['name'],'instructions':project['instructions'],
            'enabled':list(enabled),'plugins':custom,'files':files,'memory_mode':project['settings']['memory_mode'],'routing':routing,'github_repos':github_repos}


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
                    plugin_registry.resolve(c,settings['plugins'])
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
        with closing(gateway['db']()) as c,c:
            store.project(c,identifier)
            active=c.execute("SELECT 1 FROM analysis_runs WHERE project_id=? AND state IN ('queued','running')",(identifier,)).fetchone()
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
    async def plugins():
        with closing(gateway['db']()) as c:
            return [{**b,'key':b['id'],'installed':True,'runtime':'builtin'} for b in plugin_registry.BUILTINS]+[
                plugin_registry.descriptor(r) for r in c.execute('SELECT * FROM tool_plugins WHERE installed=1 ORDER BY id,version')]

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
