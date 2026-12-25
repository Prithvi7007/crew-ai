"""Scoped conversation versions reject stale context before work or publication."""
import sqlite3
import unittest

from fastapi import HTTPException
import workspace_store
from task_state import assert_conversation_version, conversation_version


class TaskContextTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON')
        self.addCleanup(self.db.close)
        self.db.executescript("""CREATE TABLE conversations(id TEXT PRIMARY KEY);
            CREATE TABLE messages(id INTEGER PRIMARY KEY,conversation_id TEXT,
                                  role TEXT,content TEXT);
            CREATE TABLE research_files(id TEXT PRIMARY KEY);
            INSERT INTO conversations VALUES ('chat'),('other');""")
        workspace_store.schema(self.db)
        self.other=workspace_store.create(self.db,'Other')['id']
        workspace_store.attach(self.db,'conversation','chat','personal')
        workspace_store.attach(self.db,'conversation','other',self.other)
        self.db.execute("INSERT INTO messages VALUES(1,'chat','user','First')")
        self.db.execute("INSERT INTO messages VALUES(2,'chat','assistant','Answer')")
        self.db.commit()

    def test_concurrent_turn_expected_version_conflict(self):
        expected=conversation_version(self.db,'personal','chat')
        self.assertEqual(expected,2)
        assert_conversation_version(self.db,'personal','chat',expected)
        self.db.execute("INSERT INTO messages VALUES(3,'chat','user','Correction')")
        with self.assertRaises(HTTPException) as exc:
            assert_conversation_version(self.db,'personal','chat',expected)
        self.assertEqual(exc.exception.status_code,409)
        assert_conversation_version(self.db,'personal','chat',3)

    def test_other_project_never_read_and_other_chat_does_not_invalidate(self):
        self.db.execute("INSERT INTO messages VALUES(3,'other','user','Other project')")
        assert_conversation_version(self.db,'personal','chat',2)
        with self.assertRaises(HTTPException) as exc:
            conversation_version(self.db,'personal','other')
        self.assertEqual(exc.exception.status_code,404)

    def test_invalid_version_rejected_without_coercion(self):
        for invalid in (-1,True,'2',None):
            with self.subTest(invalid=invalid),self.assertRaises(HTTPException) as exc:
                assert_conversation_version(self.db,'personal','chat',invalid)
            self.assertEqual(exc.exception.status_code,422)


class ObjectiveLifecycleTests(TaskContextTests):
    def setUp(self):
        super().setUp()
        from crew_core.contracts import Scope
        from v1_migrations import migrate
        self.scope=Scope(profile_id='primary',project_id='personal',actor_id='actor',permission_version='p1')
        migrate(self.db)

    def ref(self,mid,scope=None):
        from crew_core.contracts import ObjectRef
        return ObjectRef(object_id=str(mid),scope=scope or self.scope,version=1)

    def delta(self,action,mid,**kwargs):
        from task_state import ObjectiveDelta
        return ObjectiveDelta(action=action,conversation_id='chat',latest_turn=self.ref(mid),**kwargs)

    def test_edit_selected_draft_same_objective(self):
        from task_state import apply_task_delta, active_objective
        a=apply_task_delta(self.db,self.scope,'goal-a',0,self.delta('start',1))
        self.db.execute("INSERT INTO messages VALUES(3,'chat','user','Make it shorter')")
        b=apply_task_delta(self.db,self.scope,'goal-a',1,self.delta('continue',3,
            constraints=('Shorter',),selected_refs=(self.ref(2),)))
        self.assertEqual(b.objective_id,a.objective_id)
        self.assertEqual(b.version,2)
        self.assertEqual(b.user_goal,'First')
        self.assertEqual(b.selected_refs[0].object_id,'2')
        self.assertEqual(active_objective(self.db,self.scope,'chat'),b)

    def test_unrelated_request_starts_new_goal(self):
        from task_state import apply_task_delta, active_objective, get_objective
        apply_task_delta(self.db,self.scope,'goal-a',0,self.delta('start',1))
        self.db.execute("INSERT INTO messages VALUES(3,'chat','user','Build a tracker')")
        b=apply_task_delta(self.db,self.scope,'goal-b',0,self.delta('start',3))
        self.assertEqual(b.user_goal,'Build a tracker')
        self.assertEqual(active_objective(self.db,self.scope,'chat'),b)
        self.assertEqual(get_objective(self.db,self.scope,'goal-a').status,'superseded')

    def test_objective_and_response_publish_in_same_transaction(self):
        from task_state import publish_proposal,active_objective
        self.db.execute("BEGIN IMMEDIATE")
        mid=self.db.execute("INSERT INTO messages(conversation_id,role,content) VALUES('chat','user','Build a report')").lastrowid
        goal=publish_proposal(self.db,self.scope,'run-1','chat',mid,{'action':'start'},None)
        self.assertEqual(goal.user_goal,'Build a report')
        self.db.rollback()
        self.assertIsNone(active_objective(self.db,self.scope,'chat'))
        self.assertIsNone(self.db.execute('SELECT id FROM messages WHERE id=?',(mid,)).fetchone())

    def test_stale_objective_and_forged_draft_denied(self):
        from task_state import apply_task_delta
        apply_task_delta(self.db,self.scope,'goal-a',0,self.delta('start',1))
        self.db.execute("INSERT INTO messages VALUES(3,'chat','user','Correction')")
        with self.assertRaises(HTTPException) as e:
            apply_task_delta(self.db,self.scope,'goal-a',0,self.delta('continue',3))
        self.assertEqual(e.exception.status_code,409)
        self.db.execute("INSERT INTO messages VALUES(4,'other','assistant','Other draft')")
        with self.assertRaises(HTTPException) as e:
            apply_task_delta(self.db,self.scope,'goal-a',1,self.delta('continue',3,
                selected_refs=(self.ref(4),)))
        self.assertEqual(e.exception.status_code,404)

    def test_model_delta_cannot_assert_authority_or_complete_unmet_objective(self):
        from task_state import apply_task_delta, ObjectiveDelta
        from pydantic import ValidationError
        with self.assertRaises(ValidationError):
            ObjectiveDelta.model_validate({**self.delta('start',1).model_dump(),'approved':True})
        a=apply_task_delta(self.db,self.scope,'goal-a',0,
            self.delta('start',1,requirements=('Verify file',)))
        self.db.execute("INSERT INTO messages VALUES(3,'chat','user','Done?')")
        with self.assertRaises(HTTPException) as e:
            apply_task_delta(self.db,self.scope,'goal-a',a.version,self.delta('complete',3))
        self.assertEqual(e.exception.status_code,409)

    def test_current_context_uses_accepted_id_and_never_replays_prior_tools(self):
        from crew_core.contracts import TurnRequest, ResourceBudget
        from v1_migrations import accept_turn
        from task_state import resolve_context,apply_task_delta
        apply_task_delta(self.db,self.scope,'goal-a',0,self.delta('start',1))
        req=TurnRequest(client_request_id='r1',conversation_id='chat',
            expected_conversation_version=2,user_text='Thanks!',mode='standard')
        run=accept_turn(self.db,self.scope,req,existing_run_id='run-1')
        packet=resolve_context(self.db,self.scope,req,ResourceBudget(
            requested_depth='auto',verified_input_context=4096,output_allocation=512))
        self.assertEqual(packet.run_id,run.run_id)
        self.assertEqual(packet.objective.object_id,'goal-a')
        self.assertEqual(packet.recent_turns[-1].text,'Thanks!')
        self.assertEqual(packet.capability_refs,())
        self.assertEqual(packet.recent_turns[-1].trust,'user_instruction')
        self.assertTrue(all(x.source in ('user','assistant') for x in packet.recent_turns))


class TaskProposalTests(unittest.TestCase):
    def test_proposal_uses_frozen_objective_identity_not_model_identifier(self):
        from task_state import model_proposal
        with self.assertRaises(ValueError):
            model_proposal({'action':'continue'}, None)
        self.assertEqual(model_proposal({'action':'start','constraints':['Use Python']},None),
            {'action':'start','constraints':['Use Python']})
        for invalid in ({'action':'complete'}, {'action':'start','objective_id':'forged'},
                        {'action':'start','approval':True}, {'action':'start','requirements':['x'*513]}):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                model_proposal(invalid,None)

    def test_only_relevant_question_can_continue_active_task_and_no_authority(self):
        from task_state import model_proposal
        self.assertEqual(model_proposal({'action':'continue'},{'objective_id':'trusted','version':1}),
                         {'action':'continue'})
        with self.assertRaises(ValueError):
            model_proposal({'action':'pause','selected_refs':['forged']},{'objective_id':'trusted','version':1})
