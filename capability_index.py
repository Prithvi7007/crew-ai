"""CPU-only, bounded capability relevance index over live reviewed metadata.

Cached vectors have no dispatch authority. Every search receives the freshly
intersected RegistryView; metadata and grants bind the cache key. No query
text or vector is retained, and no external embedding endpoint is contacted.
"""
from collections import OrderedDict
from dataclasses import dataclass
import asyncio
import hashlib
import ipaddress
import json
import time
from urllib.parse import urlsplit

import httpx
import memory_semantic


@dataclass(frozen=True)
class Ranking:
    scores: dict[str,float]
    method: str


def local_endpoint(url):
    try:
        parsed=urlsplit(url)
        host=parsed.hostname
        return (parsed.scheme in ('http','https') and not parsed.username and not parsed.password
                and not parsed.query and not parsed.fragment and bool(parsed.port)
                and (host=='localhost' or ipaddress.ip_address(host).is_loopback))
    except (ValueError,TypeError):return False


class CapabilityIndex:
    def __init__(self,*,embed=memory_semantic.embeddings,timeout=5,ttl=300,max_snapshots=8):
        self.embed=embed
        self.timeout=timeout
        self.ttl=ttl
        self.max_snapshots=max_snapshots
        self.cache=OrderedDict()

    async def rank(self,project,view,query,url,model):
        fallback=Ranking({},'lexical')
        if not model or not local_endpoint(url) or not query.strip():return fallback
        if any(g.grant.project_id!=project for g in view.tools):return fallback
        if not view.tools:return fallback
        # Sort a private transient snapshot so order, scope, revision, or tool
        # descriptions cannot accidentally pair a vector with a different tool.
        rows=sorted(view.tools,key=lambda g:g.tool.alias)
        metadata=[(g.tool.alias,g.tool.server_id,g.tool.name,g.tool.description,
                g.tool.schema_digest,g.connection_revision,g.grant.revision) for g in rows]
        key=hashlib.sha256(json.dumps([project,url,model,metadata],ensure_ascii=False).encode()).hexdigest()
        now=time.monotonic()
        for k in list(self.cache):
            if now-self.cache[k][0]>=self.ttl:self.cache.pop(k,None)

        async def compute():
            if key in self.cache:
                _,vectors=self.cache[key]
                self.cache.move_to_end(key)
                q=(await self.embed(url,model,[query]))[0]
            else:
                docs=[f"{g.tool.name.replace('_',' ')}. {g.tool.description}" for g in rows]
                # The local embedding worker accepts bounded batches; never
                # truncate a reviewed catalog to a fixed tool count.
                texts=[query]+docs
                all_vectors=[]
                for start in range(0,len(texts),32):
                    all_vectors.extend(await self.embed(url,model,texts[start:start+32]))
                if len(all_vectors)!=len(texts):raise ValueError("Unexpected vector count")
                q,*vectors=all_vectors
            q=memory_semantic.unit(q)
            vectors=[memory_semantic.unit(v) for v in vectors]
            if len(vectors)!=len(rows) or any(len(v)!=len(q) for v in vectors):raise ValueError("Vector mismatch")
            self.cache[key]=(time.monotonic(),vectors)
            self.cache.move_to_end(key)
            while len(self.cache)>self.max_snapshots:self.cache.popitem(last=False)
            return Ranking({row.tool.alias:sum(a*b for a,b in zip(q,v))
                            for row,v in zip(rows,vectors)},'semantic')
        try:return await asyncio.wait_for(compute(),timeout=self.timeout)
        except (asyncio.TimeoutError,httpx.HTTPError,ValueError,TypeError,IndexError,KeyError):
            return fallback


INDEX=CapabilityIndex()
