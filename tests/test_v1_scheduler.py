"""Bounded queue selection, without a second execution ledger."""
import sqlite3
import unittest
from run_scheduler import choose


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.c=sqlite3.connect(':memory:')
        self.c.row_factory=sqlite3.Row
        self.addCleanup(self.c.close)
        self.c.execute('''CREATE TABLE analysis_runs(id TEXT PRIMARY KEY,request_key TEXT,
            request_json TEXT,plan_json TEXT,project_id TEXT,state TEXT,created REAL)''')

    def add(self,identifier,created,engine='v2',conv=None,scheduled=False):
        import json
        self.c.execute('INSERT INTO analysis_runs VALUES (?,?,?,?,?,?,?)',
            (identifier,'scheduled:x' if scheduled else identifier,json.dumps({'conversation_id':conv}),
             json.dumps({'engine':engine}),'personal','queued',created))

    def test_interactive_priority_and_background_aging(self):
        self.add('background',0,scheduled=True)
        self.add('interactive',5)
        self.assertEqual(choose(self.c,{},10)['id'],'interactive')
        self.assertEqual(choose(self.c,{},61)['id'],'background')

    def test_parked_v2_can_be_joined_by_independent_chat(self):
        self.add('parked',0,conv='thread')
        self.add('same-thread',1,conv='thread')
        self.add('next-chat',2,conv='other')
        running={'parked':('v2','personal','thread')}
        self.assertEqual(choose(self.c,running,3)['id'],'next-chat')
        running['next-chat']=('v2','personal','other')
        self.assertIsNone(choose(self.c,running,3))

    def test_legacy_remains_exclusive_and_no_double_select(self):
        self.add('old',0,engine='v1')
        self.add('new',1)
        self.assertEqual(choose(self.c,{},5)['id'],'old')
        self.assertIsNone(choose(self.c,{'old':('v1','personal',None)},5))
        self.assertIsNone(choose(self.c,{'new':('v2','personal',None)},5))

    def test_fence_rejects_stale_worker(self):
        from run_scheduler import bind_claim,assert_claim,ClaimLost
        self.c.execute('CREATE TABLE bai_run_claims(run_id TEXT PRIMARY KEY,token TEXT NOT NULL)')
        self.add('run',1)
        self.c.execute("UPDATE analysis_runs SET state='running' WHERE id='run'")
        bind_claim(self.c,'run','first')
        assert_claim(self.c,'run','first')
        bind_claim(self.c,'run','second')
        with self.assertRaises(ClaimLost):assert_claim(self.c,'run','first')
        assert_claim(self.c,'run','second')
        self.c.execute("UPDATE analysis_runs SET state='interrupted' WHERE id='run'")
        with self.assertRaises(ClaimLost):assert_claim(self.c,'run','second')
