"""Scoped indexed project files and receipt-backed reuse."""
import sqlite3
import unittest
from fastapi import HTTPException
from crew_core.contracts import Scope
import research_store
import workspace_store
from v1_migrations import migrate
import knowledge_store


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.c=sqlite3.connect(':memory:')
        self.c.row_factory=sqlite3.Row
        self.c.execute('PRAGMA foreign_keys=ON')
        self.addCleanup(self.c.close)
        self.c.executescript('CREATE TABLE conversations(id TEXT PRIMARY KEY);CREATE TABLE messages(id INTEGER PRIMARY KEY);')
        research_store.schema(self.c)
        workspace_store.schema(self.c)
        migrate(self.c)
        self.scope=Scope(profile_id='primary',project_id='personal',actor_id='one',permission_version='review')
        with self.c:
            self.other=workspace_store.create(self.c,'Other')['id']
            self.file=self.add('forecast.csv',b'year,demand\n2027,88000\n','personal')
            self.private=self.add('secret.txt',b'forecast demand secret value',self.other)

    def add(self,name,data,pid):
        file=research_store.put(self.c,name,data,research_store.extract(name,data))
        workspace_store.attach(self.c,'file',file['id'],pid)
        return file['id']

    def test_project_index_is_explicit_and_relevant(self):
        self.assertEqual(knowledge_store.retrieve(self.c,self.scope,'demand 2027',500),[])
        with self.c:
            a=knowledge_store.index(self.c,self.scope,self.file)
            self.assertEqual(a,knowledge_store.index(self.c,self.scope,self.file))
        hits=knowledge_store.retrieve(self.c,self.scope,'demand 2027',500)
        self.assertEqual(len(hits),1)
        self.assertIn('88000',hits[0]['text'])
        self.assertEqual(hits[0]['locator'],'lines 1-2')
        self.assertEqual(hits[0]['knowledge_ref']['version'],1)
        self.assertEqual(knowledge_store.retrieve(self.c,self.scope,'astronomy',500),[])
        self.assertEqual(knowledge_store.retrieve(self.c,self.scope.model_copy(update={'actor_id':'other'}),'demand',500),[])
        with self.assertRaises(HTTPException):
            knowledge_store.index(self.c,self.scope,self.private)

    def test_tombstone_version_and_delete_revalidate(self):
        with self.c:knowledge_store.index(self.c,self.scope,self.file)
        refs=[h['knowledge_ref'] for h in knowledge_store.retrieve(self.c,self.scope,'demand',500)]
        knowledge_store.revalidate(self.c,self.scope,refs)
        with self.c:knowledge_store.invalidate(self.c,self.scope,self.file)
        self.assertEqual(knowledge_store.retrieve(self.c,self.scope,'demand',500),[])
        with self.assertRaises(HTTPException):knowledge_store.revalidate(self.c,self.scope,refs)
        with self.c:second=knowledge_store.index(self.c,self.scope,self.file)
        self.assertGreater(second['version'],refs[0]['version'])
        with self.assertRaises(HTTPException):knowledge_store.revalidate(self.c,self.scope,refs)
        current=[h['knowledge_ref'] for h in knowledge_store.retrieve(self.c,self.scope,'demand',500)]
        with self.c:self.c.execute('DELETE FROM research_files WHERE id=?',(self.file,))
        with self.assertRaises(HTTPException):knowledge_store.revalidate(self.c,self.scope,current)

    def test_permission_revocation_and_bounded_output(self):
        with self.c:knowledge_store.index(self.c,self.scope,self.file)
        hits=knowledge_store.retrieve(self.c,self.scope,'demand',12)
        self.assertLessEqual(sum(len(h['text'].encode()) for h in hits),12)
        import json
        settings=workspace_store.project(self.c,'personal')['settings']
        settings['plugins'].remove('files')
        with self.c:self.c.execute('UPDATE projects SET settings=? WHERE id=?',(json.dumps(settings),'personal'))
        self.assertEqual(knowledge_store.retrieve(self.c,self.scope,'demand',500),[])
        with self.assertRaises(HTTPException):knowledge_store.revalidate(self.c,self.scope,[h['knowledge_ref'] for h in hits])

    def test_local_hybrid_and_offline_fallback(self):
        import asyncio
        from unittest.mock import patch
        with self.c:knowledge_store.index(self.c,self.scope,self.file)
        async def embed(endpoint,model,texts):
            self.assertEqual(endpoint,'http://127.0.0.1:18888')
            self.assertEqual(model,'fixture')
            return [[1.0,0.0] for _ in texts]
        with patch.dict('os.environ',{'CREW_MEMORY_EMBED_URL':'http://127.0.0.1:18888','CREW_MEMORY_EMBED_MODEL':'fixture'}):
            results,method=asyncio.run(knowledge_store.retrieve_hybrid(self.c,self.scope,'attendance',500,embed=embed))
            self.assertEqual(method,'local_hybrid_bounded')
            self.assertIn('88000',results[0]['text'])
        with patch.dict('os.environ',{'CREW_MEMORY_EMBED_URL':'https://external.invalid:443','CREW_MEMORY_EMBED_MODEL':'fixture'}):
            results,method=asyncio.run(knowledge_store.retrieve_hybrid(self.c,self.scope,'demand',500,embed=embed))
            self.assertEqual(method,'local_lexical')
            self.assertIn('88000',results[0]['text'])
