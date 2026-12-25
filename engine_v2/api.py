"""Authenticated operator-only Engine V2 review and decision API."""
from contextlib import closing
from dataclasses import asdict
import json
import time
from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, Field, StrictBool
from typing import Literal
import workspace_store
from . import approval_store, grant_store, runtime, operations


class Review(BaseModel):
    project_id: str
    server_id: str
    tool_name: str
    schema_digest: str
    connector_revision: str
    expected_risk: Literal['read','approval_required']
    expected_revision: str | None = None
    action: Literal['review','revoke']


class ConnectorToolReview(BaseModel):
    tool_name: str
    schema_digest: str
    connector_revision: str
    expected_risk: Literal['read','approval_required']
    expected_revision: str | None = None


class ConnectorReview(BaseModel):
    project_id: str
    server_id: str
    tools: list[ConnectorToolReview] = Field(min_length=1, max_length=256)


class Decision(BaseModel):
    project_id: str
    digest: str
    approved: StrictBool


def approval_public(row):
    public={**row,'arguments_json':json.dumps(row['arguments'],sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)}
    if row['state']=='completed':
        result=row.get('result')
        if isinstance(result,dict) and (result.get('isError') or result.get('error')):
            public['execution_status']='provider_error'
            public['provider_error']=operations.provider_error(result) or 'Provider returned an error.'
        else:
            job=operations.job_snapshot(result)
            public['execution_status']='job_'+job['state'] if job else 'provider_acknowledged'
    return public


def install(app,gateway):
    protected=[Depends(gateway['auth'])]
    db=gateway['db']
    def origin(request):
        expected=gateway['ORIGIN'] or str(request.base_url).rstrip('/')
        if request.headers.get('origin')!=expected:raise HTTPException(403,'Same-origin review required.')

    @app.get('/api/engine-v2/status',dependencies=protected)
    async def status():
        ready=runtime.enabled() and runtime.available()
        return {'enabled':runtime.enabled(),'available':ready,
                'default':'v2' if ready else 'v1','workflow_version':runtime.workflow.VERSION}

    @app.get('/api/engine-v2/catalog',dependencies=protected)
    async def catalog(project_id:str|None=None):
        runtime.require_enabled()
        from .connectors import open_catalogs
        from .registry import index_catalogs
        from .migration import collect_legacy_reads, collect_legacy_writes, preview
        import mcp_registry,mcp_direct,mcp_write
        with closing(db()) as c:
            project=workspace_store.project(c,project_id)
        async with open_catalogs() as manager:
            live,diagnostics=index_catalogs(manager.snapshots)
            with closing(db()) as c:
                project=workspace_store.project(c,project_id)
                grants={(g.review.server_id,g.review.tool_name):g for g in grant_store.list_grants(c,project['id'])}
                tools=[]
                for key,(tool,rev) in live.items():
                    g=grants.pop(key,None)
                    state='unreviewed' if g is None else 'revoked' if not g.review.active else (
                        'reviewed' if (g.review.schema_digest,g.connector_revision,g.review.risk)==(tool.schema_digest,rev,tool.risk)
                        else 'review_required')
                    tools.append({'server_id':tool.server_id,'tool_name':tool.name,'tool_alias':tool.alias,'description':tool.description,
                       'input_schema':tool.input_schema,'risk':tool.risk,'schema_digest':tool.schema_digest,
                       'connector_revision':rev,'grant_revision':g.review.revision if g else None,'status':state,'live':True})
                for g in grants.values():
                    if mcp_direct.bridge_tool(g.review.tool_name):continue
                    tools.append({'server_id':g.review.server_id,'tool_name':g.review.tool_name,'description':'Tool is not in the current catalog.',
                        'risk':g.review.risk,'schema_digest':g.review.schema_digest,'connector_revision':g.connector_revision,
                        'grant_revision':g.review.revision,'status':'unavailable' if g.review.active else 'revoked','live':False})
            try:
                selected=project['settings']['plugins']
                reads=collect_legacy_reads(mcp_registry.snapshot(selected,project_id=project['id']),mcp_registry.config(),mcp_direct.records())
                writes=collect_legacy_writes(mcp_write.grants())
                migration=[asdict(x) for x in preview(project['id'],selected,reads,manager.snapshots,legacy_writes=writes)]
            except Exception:
                migration=[];diagnostics.append(_diagnostic('Migration preview unavailable; no grants were migrated.'))
            # Reuse the existing project-scoped catalog, not a second discovery.
            import os
            from pathlib import Path
            import native_mcp_skills,skill_engine
            skills=[];skill_error=False
            try:
                roots=[Path(__file__).resolve().parents[1]/'skills']
                if extra:=os.getenv('CREW_SKILL_ROOT'):roots.append(Path(extra))
                registry=skill_engine.Registry(roots,project['id'])
                manifest=native_mcp_skills.load_bindings(roots[0]/'mcp_bindings.json')
                configured={r['id']:native_mcp_skills.connector_key(r['endpoint']) for r in mcp_direct.records()}
                skills=native_mcp_skills.management_inventory(manifest,registry,tools,
                    manager.skill_connector_keys,configured)
            except (OSError,ValueError,TypeError,KeyError,AttributeError,UnicodeError,skill_engine.yaml.YAMLError):
                skill_error=True
            return {'tools':tools,'diagnostics':[asdict(x) for x in [*manager.diagnostics,*diagnostics]],'migration':migration,
                    'skills':skills,'skill_inventory_error':skill_error}

    @app.post('/api/engine-v2/review',dependencies=protected)
    async def review(body:Review,request:Request):
        origin(request);runtime.require_enabled()
        from .connectors import open_catalogs
        from .registry import review_tool
        with closing(db()) as c:workspace_store.project(c,body.project_id)
        try:
            if body.action=='revoke':
                if not body.expected_revision:raise ValueError('Missing grant revision')
                with closing(db()) as c,c:
                    c.execute('BEGIN IMMEDIATE')
                    record=grant_store.revoke(c,body.project_id,body.server_id,body.tool_name,body.expected_revision)
            else:
                async with open_catalogs({body.server_id}) as manager:
                    with closing(db()) as c,c:
                        c.execute('BEGIN IMMEDIATE')
                        workspace_store.project(c,body.project_id)
                        record=review_tool(c,manager.snapshots,project_id=body.project_id,
                            server_id=body.server_id,tool_name=body.tool_name,schema_digest=body.schema_digest,
                            connection_revision=body.connector_revision,expected_risk=body.expected_risk,
                            expected_revision=body.expected_revision)
        except ValueError as exc:raise HTTPException(409,str(exc)) from None
        return {'grant':asdict(record)}

    @app.post('/api/engine-v2/review-connector',dependencies=protected)
    async def review_connector(body:ConnectorReview,request:Request):
        """Review only the explicitly listed, currently displayed tool contracts."""
        origin(request);runtime.require_enabled()
        from .connectors import open_catalogs
        from .registry import review_tools
        with closing(db()) as c:workspace_store.project(c,body.project_id)
        try:
            async with open_catalogs({body.server_id}) as manager:
                with closing(db()) as c,c:
                    c.execute('BEGIN IMMEDIATE')
                    workspace_store.project(c,body.project_id)
                    records=review_tools(c,manager.snapshots,project_id=body.project_id,
                                         server_id=body.server_id,
                                         tools=[{'tool_name':t.tool_name,'schema_digest':t.schema_digest,'connection_revision':t.connector_revision,
                                                 'expected_risk':t.expected_risk,'expected_revision':t.expected_revision} for t in body.tools])
        except ValueError as exc:raise HTTPException(409,str(exc)) from None
        return {'grants':[asdict(record) for record in records]}

    @app.get('/api/engine-v2/approvals',dependencies=protected)
    async def approvals(project_id:str|None=None,run_id:str|None=None):
        runtime.require_enabled()
        with closing(db()) as c:
            project=workspace_store.project(c,project_id)
            rows=approval_store.list_for_project(c,project['id'],run_id)
            result=[]
            for row in rows:
                run=c.execute('SELECT state,plan_json FROM analysis_runs WHERE id=? AND project_id=?',(row['run_id'],project['id'])).fetchone()
                if run and runtime.v2(json.loads(run['plan_json'])):
                    result.append({**approval_public(row),'run_state':run['state']})
        return {'approvals':result}

    @app.post('/api/engine-v2/approvals/{run_id}/{operation_id}/decision',dependencies=protected)
    async def decide(run_id:str,operation_id:str,body:Decision,request:Request):
        origin(request);runtime.require_enabled()
        try:
            with closing(db()) as c,c:
                c.execute('BEGIN IMMEDIATE')
                workspace_store.project(c,body.project_id)
                run=c.execute('SELECT state,plan_json FROM analysis_runs WHERE id=? AND project_id=?',(run_id,body.project_id)).fetchone()
                if not run or not runtime.v2(json.loads(run['plan_json'])):raise HTTPException(404,'Run not found in this project.')
                if run['state']!='awaiting_approval':raise HTTPException(409,'Run is not awaiting approval. Refresh the run.')
                row=approval_store.decide(c,run_id,body.project_id,operation_id,body.digest,body.approved)
                c.execute("UPDATE analysis_runs SET state='queued',updated=?,error=NULL WHERE id=? AND state='awaiting_approval'",(time.time(),run_id))
        except ValueError as exc:raise HTTPException(409,str(exc)) from None
        return {'approval':approval_public(row),'run_state':'queued'}


def _diagnostic(reason):
    from .registry import RegistryDiagnostic
    return RegistryDiagnostic('migration','',reason)
