"""OAuth App connection: test state, live repository scope, secret storage and routing."""
import asyncio
import hashlib
import base64
import json
import os
import httpx
from types import SimpleNamespace
from urllib.parse import parse_qs,urlsplit

import pytest
import github_connection as gh
import github_tools
import tool_routing


@pytest.fixture
def app_config(tmp_path,monkeypatch):
    monkeypatch.setenv('CREW_AI_DB',str(tmp_path/'chat.db'))
    monkeypatch.setenv('CREW_AI_ORIGIN','https://crew.example')
    monkeypatch.setenv('CREW_GITHUB_APP_CLIENT_ID','Iv1.test-app')
    monkeypatch.setenv('CREW_GITHUB_APP_CLIENT_SECRET','fixture-secret-not-a-real-credential')
    monkeypatch.setenv('CREW_GITHUB_APP_SLUG','crew-test')
    monkeypatch.setenv('CREW_GITHUB_APP_CALLBACK_URL','https://crew.example/api/github/callback')
    return gh.config()


def record(cfg):
    return {**gh.token_record(cfg,{'access_token':'fixture-user-token','refresh_token':'fixture-refresh-token',
             'expires_in':28800,'refresh_token_expires_in':100000}), 'login':'owner','repos':['owner/repo']}


def test_workspace_credentials_are_separate_and_private(app_config):
    gh.save('personal',record(app_config))
    assert github_tools.configured('personal')
    assert not github_tools.configured('other')
    assert github_tools.allowed('personal')==['owner/repo']
    assert gh.directory().stat().st_mode & 0o777==0o700
    path=gh.directory()/gh.filename('personal')
    assert path.stat().st_mode & 0o777==0o600
    path.chmod(0o644)
    assert not github_tools.configured('personal')


def test_live_permissions_intersect_frozen_scope(app_config,monkeypatch):
    gh.save('personal',record(app_config))
    async def discover(cfg,token):
        assert token=='fixture-user-token'
        return 'owner',['owner/new']
    monkeypatch.setattr(gh,'discover',discover)
    result=asyncio.run(github_tools.execute({'operation':'repositories'},'personal',['owner/repo']))
    assert 'error' in result
    assert github_tools.allowed('personal')==['owner/new']
    assert 'fixture-user-token' not in json.dumps(result)
    asyncio.run(gh.disconnect('personal'))
    assert not github_tools.configured('personal')


def test_refresh_rotates_before_scope_lookup(app_config,monkeypatch):
    old=record(app_config);old['expires']=0;gh.save('personal',old)
    async def exchange(cfg,**fields):
        assert fields['grant_type']=='refresh_token'
        return {'access_token':'replacement-access','refresh_token':'replacement-refresh',
                'expires_in':28800,'refresh_token_expires_in':100000}
    async def discover(cfg,token):
        assert gh.load('personal')['refresh']=='replacement-refresh'
        assert token=='replacement-access'
        return 'owner',['owner/repo']
    monkeypatch.setattr(gh,'exchange',exchange);monkeypatch.setattr(gh,'discover',discover)
    assert asyncio.run(gh.access('personal'))==('replacement-access',['owner/repo'])


def test_auto_routing_is_permission_bound():
    def route(text,enabled,mode='auto',previous=''):
        req=SimpleNamespace(content=text,python=False,web_search=False,github=False,tool_mode=mode)
        return tool_routing.route(req,enabled,previous)['github']
    assert route('List my GitHub repositories',['github'])
    assert route('Now',['github'],previous='Can you access GitHub?')
    assert not route('List my GitHub repositories',[])
    assert not route('List my GitHub repositories',['github'],'off')
    assert not route('List my GitHub repositories',['github'],'manual')
    assert not route("Don't access GitHub",['github'])
    assert not route('What is GitHub?',['github'])


def test_callback_state_pkce_and_no_secret_in_database(app_config,monkeypatch,tmp_path):
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.testclient import TestClient
    import sqlite3
    import workspace_store
    def db():
        c=sqlite3.connect(tmp_path/'chat.db')
        c.row_factory=sqlite3.Row
        workspace_store.schema(c)
        return c
    def auth(request:Request):
        if request.headers.get('authorization')!='Basic fixture-owner':
            raise HTTPException(401,'Authentication required')
    app=FastAPI()
    gh.install(app,{'auth':auth,'db':db})
    gh.PENDING.clear()
    exchanged=[]
    async def exchange(cfg,**fields):
        exchanged.append(fields)
        return {'access_token':'fixture-user-token','refresh_token':'fixture-refresh-token',
                'expires_in':28800,'refresh_token_expires_in':100000}
    async def discover(cfg,token):
        return 'owner',['owner/repo']
    monkeypatch.setattr(gh,'exchange',exchange)
    monkeypatch.setattr(gh,'discover',discover)
    headers={'Authorization':'Basic fixture-owner','Origin':'https://crew.example'}
    with TestClient(app,base_url='https://crew.example',headers=headers,follow_redirects=False) as c:
        assert c.post('/api/github/connect',headers={'Origin':'https://evil.example'}).status_code==403
        assert c.post('/api/github/connect',headers={'Authorization':'bad'}).status_code==401
        started=c.post('/api/github/connect')
        assert started.status_code==200
        parsed=urlsplit(started.json()['url']);q=parse_qs(parsed.query)
        assert parsed.hostname=='github.com' and q['code_challenge_method']==['S256']
        assert c.get('/api/github/callback?state=wrong&code=fixture').status_code==400
        assert not exchanged
        state=q['state'][0]
        response=c.get('/api/github/callback',params={'state':state,'code':'fixture'})
        assert response.status_code==303
        assert response.headers['location'].startswith('/?github=connected')
        verifier=exchanged[0]['code_verifier']
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        assert q['code_challenge']==[challenge]
        status=c.get('/api/github/status').json()
        assert status['connected'] and status['repository_count']==1
        assert 'fixture-user-token' not in json.dumps(status)
        assert c.get('/api/github/callback',params={'state':state,'code':'fixture'}).status_code==400
        with db() as conn:
            assert 'github' in workspace_store.project(conn,'personal')['settings']['plugins']
            assert 'fixture-user-token' not in '\n'.join(conn.iterdump())
        assert c.post('/api/github/disconnect').status_code==200
        assert not c.get('/api/github/status').json()['connected']


@pytest.mark.parametrize('permissions',[
    {'metadata':'read','contents':'read'},
    {'metadata':'read','contents':'write','pull_requests':'write','actions':'write'},
    {'metadata':'read','repository_projects':'admin'},
    {'metadata':'read','single_file':'none'},
])
def test_discover_accepts_granted_app_permissions(app_config,monkeypatch,permissions):
    calls=[]
    async def api(path,token,**params):
        calls.append(path)
        if path=='/user':
            return {'login':'owner'}
        if path=='/user/installations':
            return {'total_count':3,'installations':[
                {'id':99,'app_slug':'other-app','permissions':{'contents':'write'}},
                {'id':1,'app_slug':'crew-test','permissions':permissions},
                {'id':2,'app_slug':'crew-test','permissions':permissions,'suspended_at':'2026-12-13T00:00:00Z'},
            ]}
        assert path=='/user/installations/1/repositories'
        return {'total_count':1,'repositories':[{'full_name':'owner/repo'}]}
    monkeypatch.setattr(gh,'api',api)
    assert asyncio.run(gh.discover(app_config,'fixture-user-token'))==('owner',['owner/repo'])
    assert calls==['/user','/user/installations','/user/installations/1/repositories']


@pytest.mark.parametrize('permissions',[None,[], 'write',{'contents':True},{'contents':{}},
                                        {'contents':['read']},{'contents':'owner'}])
def test_discover_rejects_malformed_permission_metadata(app_config,monkeypatch,permissions):
    async def api(path,token,**params):
        if path=='/user':return {'login':'owner'}
        assert path=='/user/installations'
        return {'total_count':1,'installations':[{'id':1,'app_slug':'crew-test','permissions':permissions}]}
    monkeypatch.setattr(gh,'api',api)
    with pytest.raises(gh.ConnectionError,match='invalid installation permissions'):
        asyncio.run(gh.discover(app_config,'fixture-user-token'))


@pytest.mark.parametrize('contents',['read','write'])
def test_callback_and_repository_read_use_existing_app_grants(app_config,monkeypatch,tmp_path,contents):
    from contextlib import closing
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import sqlite3
    import workspace_store
    def db():
        c=sqlite3.connect(tmp_path/'chat.db');c.row_factory=sqlite3.Row
        workspace_store.schema(c)
        return c
    app=FastAPI();gh.install(app,{'auth':lambda:None,'db':db});gh.PENDING.clear()
    calls=[];exchanged=[]
    def handler(req):
        calls.append((req.method,req.url.host,req.url.path))
        if req.url.host=='github.com':
            assert req.method=='POST' and req.url.path=='/login/oauth/access_token'
            exchanged.append(parse_qs(req.content.decode()))
            return httpx.Response(200,json={'access_token':'fixture-user-token','refresh_token':'fixture-refresh-token',
                'expires_in':28800,'refresh_token_expires_in':100000})
        assert req.url.host=='api.github.com' and req.method=='GET'
        if req.url.path=='/user':return httpx.Response(200,json={'login':'owner'})
        if req.url.path=='/user/installations':
            return httpx.Response(200,json={'total_count':1,'installations':[{'id':1,'app_slug':'crew-test',
                'permissions':{'metadata':'read','contents':contents,'pull_requests':contents,'actions':contents}}]})
        if req.url.path=='/user/installations/1/repositories':
            return httpx.Response(200,json={'total_count':1,'repositories':[{'full_name':'owner/repo'}]})
        assert req.url.path=='/repos/owner/repo/contents/README.md'
        return httpx.Response(200,json={'type':'file','encoding':'base64','sha':'a'*40,
                                      'content':base64.b64encode(b'authorized repository text').decode()})
    original=httpx.AsyncClient
    monkeypatch.setattr(gh.httpx,'AsyncClient',lambda *args,**kwargs:original(*args,transport=httpx.MockTransport(handler),**kwargs))
    with TestClient(app,base_url='https://crew.example',headers={'Origin':'https://crew.example'},follow_redirects=False) as c:
        started=c.post('/api/github/connect');query=parse_qs(urlsplit(started.json()['url']).query)
        response=c.get('/api/github/callback',params={'state':query['state'][0],'code':'fixture-authorization-code'})
        assert response.status_code==303
        assert parse_qs(urlsplit(response.headers['location']).query)=={'github':['connected'],'project_id':['personal']}
        verifier=exchanged[0]['code_verifier'][0]
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        assert query['code_challenge']==[challenge]
        status=c.get('/api/github/status').json()
        assert status['connected'] and status['account']=='owner' and status['repository_count']==1
        assert 'fixture-user-token' not in json.dumps(status)
        result=asyncio.run(github_tools.execute({'operation':'file','repository':'owner/repo','path':'README.md'},'personal',['owner/repo']))
        assert result['text']=='authorized repository text'
        for request in ({'operation':'write','repository':'owner/repo','path':'README.md'},
                        {'operation':'file','repository':'owner/other','path':'README.md'}):
            assert 'error' in asyncio.run(github_tools.execute(request,'personal',['owner/repo']))
        assert [call for call in calls if call[2].startswith('/repos/')]==[('GET','api.github.com','/repos/owner/repo/contents/README.md')]
        assert all(method=='GET' for method,host,path in calls if host=='api.github.com')
        with closing(db()) as connection:
            assert 'fixture-user-token' not in '\n'.join(connection.iterdump())


@pytest.mark.parametrize('case,expected', [
    ('no_repos','install_required'),
    ('legacy_write_permissions','provider_error'),
    ('missing_refresh','token_expiry'),
    ('denied','cancelled'),
    ('provider_payload','provider_error'),
    ('disk_failure','storage_error'),
])
def test_callback_failure_categories_are_safe(app_config,monkeypatch,tmp_path,case,expected):
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    import sqlite3
    import workspace_store
    def db():
        c=sqlite3.connect(tmp_path/'chat.db')
        c.row_factory=sqlite3.Row
        workspace_store.schema(c)
        return c
    app=FastAPI()
    gh.install(app,{'auth':lambda: None,'db':db})
    gh.PENDING.clear()
    exchanged=[]
    async def exchange(cfg,**fields):
        exchanged.append(fields)
        if case=='provider_payload':
            raise gh.ConnectionError('private-provider-token', 'private-provider-token')
        return {'access_token':'fixture-user-token','refresh_token':None if case=='missing_refresh' else 'fixture-refresh-token',
                'expires_in':28800,'refresh_token_expires_in':100000}
    async def discover(cfg,token):
        if case=='legacy_write_permissions':
            raise gh.ConnectionError('sensitive details','write_permissions')
        return 'owner',[] if case=='no_repos' else ['owner/repo']
    def broken_save(*args):
        raise OSError('private-path-and-token')
    monkeypatch.setattr(gh,'exchange',exchange)
    monkeypatch.setattr(gh,'discover',discover)
    if case=='disk_failure':
        monkeypatch.setattr(gh,'save',broken_save)
    with TestClient(app,base_url='https://crew.example',headers={'Origin':'https://crew.example'},follow_redirects=False) as c:
        started=c.post('/api/github/connect')
        state=parse_qs(urlsplit(started.json()['url']).query)['state'][0]
        params={'state':state}
        params.update({'error':'access_denied'} if case=='denied' else {'code':'fixture-private-code'})
        failed=c.get('/api/github/callback',params=params)
        assert failed.status_code==303
        location=failed.headers['location']
        q=parse_qs(urlsplit(location).query)
        assert q=={'github':['error'],'project_id':['personal'],'github_reason':[expected]}
        assert 'private' not in location and 'fixture' not in location
        assert not c.get('/api/github/status').json()['connected']
        assert c.get('/api/github/callback',params=params).status_code==400
        if case=='denied':
            assert not exchanged


def test_disconnected_github_submission_is_actionable_conflict(app_config,monkeypatch):
    from fastapi import HTTPException
    import workspace_api
    monkeypatch.setattr(workspace_api.store,'project',lambda c,p:{'id':'personal','settings':{'plugins':['github']}})
    monkeypatch.setattr(workspace_api.plugin_registry,'resolve',lambda c,enabled:[])
    req=SimpleNamespace(project_id='personal',conversation_id=None,content='List my GitHub repositories',
                        tool_mode='auto',github=False,web_search=False,python=False,file_ids=[])
    req.model_copy=lambda update: SimpleNamespace(**{**vars(req),**update})
    with pytest.raises(HTTPException) as error:
        workspace_api.freeze(None,req)
    assert error.value.status_code==409
    assert 'Connect GitHub' in error.value.detail
