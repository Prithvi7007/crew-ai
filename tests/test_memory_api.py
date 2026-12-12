from contextlib import closing
import pytest
from fastapi.testclient import TestClient
import app as a

@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.setattr(a,'DB',tmp_path/'chat.db');monkeypatch.setattr(a,'PASSWORD','test-password-long-enough')
    with TestClient(a.app) as c:c.auth=(a.USERNAME,a.PASSWORD);yield c

def test_authenticated_memory_crud_scope_and_stale_edits(client):
    c=client;p=c.post('/api/projects',json={'name':'A'}).json()['id'];q=c.post('/api/projects',json={'name':'B'}).json()['id']
    body={'key':'answer style','text':'Concise paragraphs'}
    assert c.post('/api/memory',params={'project_id':p},json=body,auth=('bad','bad')).status_code==401
    assert c.post('/api/memory',params={'project_id':p},json=body,headers={'Origin':'https://evil.invalid'}).status_code==403
    r=c.post('/api/memory',params={'project_id':p},json=body);assert r.status_code==200,r.text
    item=r.json();url='/api/memory/'+str(item['id'])
    assert c.get('/api/memory',params={'project_id':q}).json()['items']==[]
    assert c.patch(url,params={'project_id':q},json={'version':item['version'],'text':'wrong'}).status_code==404
    r=c.patch(url,params={'project_id':p},json={'version':item['version'],'text':'Use bullets'});assert r.status_code==200
    assert c.patch(url,params={'project_id':p},json={'version':item['version'],'text':'stale'}).status_code==409
    assert c.delete(url,params={'project_id':p,'version':r.json()['version']}).status_code==204
    assert c.get('/api/memory',params={'project_id':p}).json()['items']==[]
    c.post('/api/memory',params={'project_id':p},json=body)
    assert c.delete('/api/projects/'+p).status_code==204
    with closing(a.db()) as db:assert db.execute('SELECT count(*) FROM project_memories').fetchone()[0]==0

def test_memory_mode_and_validation_are_reachable(client):
    c=client
    assert c.patch('/api/projects/personal',json={'settings':{'memory_mode':'off'}}).json()['settings']['memory_mode']=='off'
    assert c.patch('/api/projects/personal',json={'settings':{'memory_mode':'nonsense'}}).status_code==422
    assert c.post('/api/memory',json={'key':'   ','text':'x'}).status_code==422
    assert c.get('/api/memory?limit=101').status_code==422
    assert c.delete('/api/memory').status_code==204
