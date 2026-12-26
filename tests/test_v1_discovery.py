"""Capability ranking never expands a reviewed registry or grants dispatch."""
import asyncio
import unittest
from engine_v2.catalog import normalize_catalog
from engine_v2.registry import RegistryView,GrantedTool
from engine_v2.grant_types import ReviewedGrant
from engine_v2.exposure import select,model_schema,schema_bytes,SEARCH_SCHEMA


def view(project='p',revision='r',names=('weather','repo_status')):
    catalog=normalize_catalog('connector',[{'name':n,'description':n.replace('_',' ') + (' long description'*1000 if n=='huge' else ''),
                                          'inputSchema':{'type':'object'}} for n in names])
    return RegistryView(tuple(GrantedTool(t,ReviewedGrant(project,'connector',t.name,t.schema_digest,
                                    t.risk,revision),'connection') for t in catalog.tools),())


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_semantic_score_used_even_when_all_fit_and_exact_precedence(self):
        v=view()
        names={g.tool.name:g.tool.alias for g in v.tools}
        scores={names['weather']:.9,names['repo_status']:.1}
        self.assertEqual(select(v,'forecast',10000,semantic_scores=scores).selected_aliases[0],names['weather'])
        self.assertEqual(select(v,'Use repo_status',10000,semantic_scores=scores).selected_aliases[0],names['repo_status'])
        budget=schema_bytes([SEARCH_SCHEMA])+max(schema_bytes([model_schema(g)]) for g in v.tools)
        self.assertEqual(select(view(names=('weather','repo_status','huge')),'Use repo_status',budget,semantic_scores=scores).selected_aliases,(names['repo_status'],))

    async def test_embeddings_cache_key_is_exact_scope_and_catalog(self):
        from capability_index import CapabilityIndex
        calls=[]
        async def embed(url,model,texts):
            calls.append(texts);return [[1.,0.] if 'weather' in t else [0.,1.] for t in texts]
        idx=CapabilityIndex(embed=embed)
        v=view()
        first=await idx.rank('p',v,'weather','http://127.0.0.1:1234','model')
        self.assertEqual(first.method,'semantic')
        self.assertEqual(len(first.scores),2)
        await idx.rank('p',v,'weather','http://127.0.0.1:1234','model')
        self.assertEqual(len(calls[1]),1)
        await idx.rank('p',view(revision='r2'),'weather','http://127.0.0.1:1234','model')
        self.assertEqual(len(calls[2]),3)
        await idx.rank('other',view(project='other'),'weather','http://127.0.0.1:1234','model')
        self.assertEqual(len(calls[3]),3)
        filtered=await idx.rank('p',view(names=('weather',)),'weather','http://127.0.0.1:1234','model')
        self.assertEqual(set(filtered.scores),{view(names=('weather',)).tools[0].tool.alias})

    async def test_timeout_falls_back_and_nonlocal_endpoint_never_receives_query(self):
        from capability_index import CapabilityIndex
        count=0
        async def embed(*args):
            nonlocal count
            count+=1;await asyncio.sleep(.1)
        idx=CapabilityIndex(embed=embed,timeout=.01)
        result=await idx.rank('p',view(),'private question','http://127.0.0.1:1234','model')
        self.assertEqual((result.method,result.scores),('lexical',{}))
        self.assertEqual(count,1)
        result=await idx.rank('p',view(),'private question','https://example.com','model')
        self.assertEqual((result.method,result.scores),('lexical',{}))
        self.assertEqual(count,1)

    async def test_wrong_project_records_not_considered(self):
        from capability_index import CapabilityIndex
        async def never(*args):self.fail('Wrong scope must not reach embeddings')
        result=await CapabilityIndex(embed=never).rank('other',view(),'forecast','http://127.0.0.1:1234','model')
        self.assertEqual(result.scores,{})
