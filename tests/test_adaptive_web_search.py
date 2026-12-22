import asyncio
import json

import httpx
import pytest

from web_research import AdaptiveSearch, SearchUnavailable, search

ENDPOINT='http://127.0.0.1:18182'

def row(name, category='general', enabled=True):
    return {'name':name,'categories':[category],'enabled':enabled}

def result(name='example', count=1):
    return {'results':[{'url':f'https://example.org/{name}/{i}','title':f'Result {i}',
                       'content':'Actual public excerpt about forecasting.','engines':[name]}
                       for i in range(count)]}

def execute(router, handler, query='forecasting', **options):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await search(ENDPOINT,query,client,router=router,**options)
    return asyncio.run(run())

def test_exhausts_dynamic_catalog_not_round_ceiling():
    names=[f'engine-{i}' for i in range(40)]
    calls=[]
    def handler(request):
        if request.url.path=='/config':
            return httpx.Response(200,json={'engines':[row(n) for n in names]+[row('disabled',enabled=False)]})
        name=request.url.params['engines'];calls.append(name)
        assert name in names
        if len(calls)<len(names):
            return httpx.Response(200,json={'results':[],'unresponsive_engines':[[name,'Too many requests']]})
        return httpx.Response(200,json=result(name, count=34))
    got=execute(AdaptiveSearch(ENDPOINT),handler)
    assert len(calls)==len(set(calls))==40
    assert len(got)==34 and len(got.attempts)==40
    assert all(a['status']=='rate_limited' for a in got.attempts[:-1])
    assert got.attempts[-1]['status']=='returned'
    assert all(s['search_engines']==[calls[-1]] for s in got)

def test_health_and_live_catalog_reselect_without_prior_engine_list():
    engines=[row('specialist','science'),row('first'),row('second')]
    calls=[]
    def handler(request):
        if request.url.path=='/config':return httpx.Response(200,json={'engines':engines})
        name=request.url.params['engines'];calls.append(name)
        if name=='specialist':return httpx.Response(200,json={'results':[],'unresponsive_engines':[[name,'Suspended: CAPTCHA']]})
        return httpx.Response(200,json=result(name))
    router=AdaptiveSearch(ENDPOINT)
    got=execute(router,handler,category='science')
    assert calls[0]=='specialist' and got.attempts[0]['status']=='suspended'
    winner=calls[-1]
    calls.clear()
    execute(router,handler,category='science')
    assert calls==[winner]
    engines[:]=[row('discovered-new','science')]
    calls.clear()
    execute(router,handler,category='science')
    assert calls==['discovered-new'] and set(router.health)=={'discovered-new'}

def test_query_intent_and_dynamic_category():
    calls=[]
    def handler(request):
        if request.url.path=='/config':
            return httpx.Response(200,json={'engines':[row('generic'),row('dynamic-news','news'),row('dynamic-science','science')]})
        calls.append(request.url.params['engines'])
        return httpx.Response(200,json=result(calls[-1]))
    execute(AdaptiveSearch(ENDPOINT),handler,query='latest news')
    assert calls==['dynamic-news']
    calls.clear()
    execute(AdaptiveSearch(ENDPOINT),handler,query='paper',category='science')
    assert calls==['dynamic-science']

def test_endpoint_rate_limit_not_evaded():
    calls=[]
    def handler(request):
        if request.url.path=='/config':
            return httpx.Response(200,json={'engines':[row('a'),row('b')]})
        calls.append(request.url.params['engines'])
        return httpx.Response(429,headers={'Retry-After':'3600'})
    router=AdaptiveSearch(ENDPOINT)
    with pytest.raises(SearchUnavailable,match='rate limited') as exc:
        execute(router,handler)
    assert len(calls)==1 and exc.value.attempts[0]['status']=='endpoint_error'
    with pytest.raises(SearchUnavailable,match='retry deadline'):execute(router,handler)
    assert len(calls)==1

def test_context_capacity_not_fixed_result_count_and_public_only():
    def handler(request):
        if request.url.path=='/config':return httpx.Response(200,json={'engines':[row('discovered')]})
        data=result('discovered',count=50)
        data['results'] += [data['results'][0],{'url':'http://127.0.0.1/','content':'private'},
                            {'url':'https://example.org/empty','content':' '},
                            {'url':'https://user:pw@example.org/','content':'not public'}]
        return httpx.Response(200,json=data)
    got=execute(AdaptiveSearch(ENDPOINT),handler,context_bytes=7000)
    assert len(got)>5 and len(got)<50
    assert len(json.dumps(list(got),ensure_ascii=False).encode())<=7000
    assert len({s['url'] for s in got})==len(got)
    assert all(s['url'].startswith('https://example.org/discovered/') for s in got)
    assert len(execute(AdaptiveSearch(ENDPOINT),handler))==50

def test_all_unavailable_honest_and_no_repeated_engine():
    calls=[]
    def handler(request):
        if request.url.path=='/config':return httpx.Response(200,json={'engines':[row('foo'),row('bar')]})
        calls.append(request.url.params['engines'])
        return httpx.Response(200,json={'results':[]})
    got=execute(AdaptiveSearch(ENDPOINT),handler)
    assert got==[] and len(got.attempts)==len(set(calls))==2

def test_legacy_gateway_without_config_support():
    def handler(request):
        if request.url.path=='/config':return httpx.Response(404)
        assert 'engines' not in request.url.params
        return httpx.Response(200,json=result())
    got=execute(AdaptiveSearch(ENDPOINT),handler)
    assert len(got)==1 and got.attempts==[{'engine':None,'status':'returned','sources':1}]

def test_empty_catalog_does_not_default_to_unapproved_engines():
    def handler(request):
        assert request.url.path=='/config'
        return httpx.Response(200,json={'engines':[row('disabled',enabled=False)]})
    assert execute(AdaptiveSearch(ENDPOINT),handler)==[]
