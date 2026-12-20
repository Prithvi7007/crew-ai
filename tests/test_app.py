import json
import httpx
import pytest
from fastapi.testclient import TestClient
import app as a


def test_chat_and_history(tmp_path, monkeypatch):
    monkeypatch.setattr(a, 'DB', tmp_path/'test.db')
    monkeypatch.setattr(a, 'PASSWORD', 'test-password-long-enough')
    monkeypatch.setattr(a, 'ORIGIN', '')
    auth=(a.USERNAME,a.PASSWORD)
    real=httpx.AsyncClient
    def handler(req):
        if req.url.path=='/api/tags':
            return httpx.Response(200,json={'models':[{'name':'qwen-test','size':100}]})
        body=json.loads(req.content)
        assert body['stream'] is True
        assert body['messages'][-1]['content']
        return httpx.Response(200,text='\n'.join([json.dumps({'message':{'content':'Hello '},'done':False}),json.dumps({'message':{'content':'world'},'done':False}),json.dumps({'done':True,'eval_count':2,'eval_duration':1000000000,'load_duration':1000000,'done_reason':'stop'})])+'\n')
    monkeypatch.setattr(a.httpx,'AsyncClient',lambda *args,**kwargs:real(transport=httpx.MockTransport(handler)))
    with TestClient(a.app) as c:
        assert c.get('/').status_code==401
        assert c.get('/',auth=auth).status_code==200
        assert c.get('/api/models',auth=auth).json()[0]['name']=='qwen-test'
        assert c.post('/api/chat',auth=auth,json={'model':'invalid','content':'hi'}).status_code==400
        assert c.post('/api/chat',auth=auth,headers={'Origin':'https://evil.example'},json={'model':'qwen-test','content':'hi'}).status_code==403
        r=c.post('/api/chat',auth=auth,json={'model':'qwen-test','content':'hi'})
        assert r.status_code==200,r.text
        ev=[json.loads(x) for x in r.text.splitlines()]
        assert ''.join(x['content'] for x in ev if x['type']=='delta')=='Hello world'
        cid=ev[-1]['conversation_id'];assert ev[-1]['metrics']['tps']==2
        assert c.get('/api/conversations',auth=auth).json()[0]['id']==cid
        assert ev[-1]['metrics']['workflow']=='langgraph-v1'
        saved=c.get('/api/conversations/'+cid,auth=auth).json()['messages']
        assert [{k:m[k] for k in ('role','content')} for m in saved]==[{'role':'user','content':'hi'},{'role':'assistant','content':'Hello world'}]
        assert 'evidence' in saved[-1]
        assert c.post('/api/chat',auth=auth,json={'model':'qwen-test','content':'next','conversation_id':cid}).status_code==200
        assert len(c.get('/api/conversations/'+cid,auth=auth).json()['messages'])==4


def test_incomplete_stream_is_not_persisted(tmp_path, monkeypatch):
    monkeypatch.setattr(a, 'DB', tmp_path/'test.db')
    monkeypatch.setattr(a, 'PASSWORD', 'test-password-long-enough')
    auth=(a.USERNAME,a.PASSWORD)
    real=httpx.AsyncClient
    def handler(req):
        if req.url.path=='/api/tags':
            return httpx.Response(200,json={'models':[{'name':'qwen-test'}]})
        return httpx.Response(200,text=json.dumps({'message':{'content':'partial'},'done':False})+'\n')
    monkeypatch.setattr(a.httpx,'AsyncClient',lambda *args,**kwargs:real(transport=httpx.MockTransport(handler)))
    with TestClient(a.app) as c:
        r=c.post('/api/chat',auth=auth,json={'model':'qwen-test','content':'hi'})
        assert json.loads(r.text.splitlines()[-1])['type']=='error'
        assert c.get('/api/conversations',auth=auth).json()==[]
        assert not a.lock.locked()


def test_missing_password_denies_access(monkeypatch):
    monkeypatch.setattr(a,'PASSWORD','')
    with TestClient(a.app) as c:
        assert c.get('/',auth=(a.USERNAME,'guess')).status_code==503


@pytest.mark.parametrize('password', ['aBC1-234', 'aBC1-2345678901', 'test-password-long-enough'])
def test_valid_shorter_password_authenticates_and_wrong_credentials_are_rejected(monkeypatch, password):
    monkeypatch.setattr(a, 'PASSWORD', password)
    with TestClient(a.app) as c:
        assert c.get('/api/status', auth=(a.USERNAME, password)).status_code == 200
        assert c.get('/api/status', auth=(a.USERNAME, 'wrong-password')).status_code == 401
        assert c.get('/api/status', auth=('wrong-user', password)).status_code == 401
        assert c.get('/api/status').status_code == 401


def test_password_under_eight_still_fails_closed(monkeypatch):
    monkeypatch.setattr(a, 'PASSWORD', 'seven77')
    with TestClient(a.app) as c:
        assert c.get('/api/status', auth=(a.USERNAME, 'seven77')).status_code == 503
