"""Synthetic contract tests; runnable under unittest or pytest, no provider calls."""
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from crew_core.contracts import (
    Artifact, Capability, ContextPacket, Evidence, Job, Objective, OperationRef,
    ResourceBudget, Response, ResultEnvelope, RunEvent, Scope, Trace, Trigger,
    TurnRequest, canonical_digest,
)
from v1_migrations import (
    Conflict, MigrationError, ScopeDenied, accept_turn, append_event, migrate,
    read_events, accepted_ref,
)


def scope(project="personal", profile="test-profile", actor="test-actor", permission="p1"):
    return Scope(profile_id=profile, project_id=project, actor_id=actor,
                 permission_version=permission)


def request(text="Hello", key="req-1"):
    return TurnRequest(client_request_id=key, user_text=text, mode="standard")


def event(run_id, event_id=None, **kwargs):
    return RunEvent(event_id=event_id or str(uuid4()), run_id=run_id,
                    type="run.started", stage="accepted", event_time=datetime.now(timezone.utc),
                    correlation_id=run_id, **kwargs)


class ContractTests(unittest.TestCase):
    def test_invalid_scope_and_extra_contract_fields_rejected(self):
        for fields in ({"profile_id": ""}, {"actor_id": 123}, {"project_id": "a\n"},
                       {"permission_version": " "}, {"unknown_authority": True}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                Scope.model_validate({**scope().model_dump(), **fields})
        with self.assertRaises(ValidationError):
            TurnRequest.model_validate({**request().model_dump(), "profile_id": "forged"})
        with self.assertRaises(ValidationError):
            TurnRequest(client_request_id="r", user_text="x", mode="turbo")
        with self.assertRaises(ValidationError):
            TurnRequest(client_request_id="r", user_text="x", mode="smart", conversation_id="c")

    def test_nonfinite_version_and_timestamp_rejected(self):
        with self.assertRaises(ValidationError):
            RunEvent(event_id="id", run_id="r", type="run.started", stage="accepted",
                     event_time=datetime(2026, 1, 1), correlation_id="r")
        with self.assertRaises(ValidationError):
            ResourceBudget(requested_depth="auto", verified_input_context=4096,
                           output_allocation=512, remaining_coverage=float("nan"))
        with self.assertRaises(ValidationError):
            Scope.model_validate({**scope().model_dump(), "schema_version": 2})

    def test_canonical_digest_is_order_independent_and_rejects_nonfinite(self):
        self.assertEqual(canonical_digest({"a": 2, "b": 1}), canonical_digest({"b": 1, "a": 2}))
        with self.assertRaises(ValueError):
            canonical_digest({"x": float("inf")})

    def test_json_ingress_strict_timestamp_and_block_discrimination(self):
        response = Response.model_validate_json(json.dumps({
            "response_id":"r","run_id":"run","outcome":"completed",
            "blocks":[{"type":"text","text":"Synthetic answer"}]}))
        self.assertEqual(response.blocks[0].text, "Synthetic answer")
        with self.assertRaises(ValidationError):
            Response.model_validate_json(json.dumps({
                "response_id":"r","run_id":"run","outcome":"completed",
                "blocks":[{"type":"artifact","text":"fake link"}]}))
        raw = event("r").model_dump_json()
        self.assertEqual(RunEvent.model_validate_json(raw).run_id, "r")

    def test_all_canonical_types_have_closed_versioned_contracts(self):
        for cls in (Scope, TurnRequest, Objective, ContextPacket, Capability,
                    OperationRef, ResultEnvelope, Evidence, Job, Artifact, Response,
                    RunEvent, ResourceBudget, Trigger, Trace):
            self.assertEqual(cls.model_config["extra"], "forbid", cls.__name__)
            self.assertEqual(cls.model_config["strict"], True, cls.__name__)
            self.assertEqual(cls.model_fields["schema_version"].default, 1, cls.__name__)


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/"test.db"
        self.conn = sqlite3.connect(self.path)
        self.addCleanup(self.conn.close)
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("CREATE TABLE projects(id TEXT PRIMARY KEY)")
        self.conn.execute("CREATE TABLE conversations(id TEXT PRIMARY KEY)")
        self.conn.execute("CREATE TABLE research_files(id TEXT PRIMARY KEY)")
        self.conn.executemany("INSERT INTO projects VALUES (?)",[("personal",),("separate",)])
        self.conn.execute("CREATE TABLE legacy_messages(id INTEGER PRIMARY KEY, content TEXT)")
        self.conn.execute("INSERT INTO legacy_messages VALUES(1,'synthetic')")
        self.conn.commit()
        self.assertEqual(migrate(self.conn), 6)

    def test_migration_twice_preserves_rows(self):
        self.assertEqual(6, migrate(self.conn))
        self.assertEqual(self.conn.execute("SELECT * FROM legacy_messages").fetchall(), [(1, "synthetic")])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM bai_schema_migrations").fetchone()[0], 6)

    def test_existing_v1_upgrade_preserves_original_checksum_and_accepted_run(self):
        first=accept_turn(self.conn,scope(),request())
        # Restore an exact v1 state: retain migration 1's recorded checksum and
        # all accepted rows, remove only migration 2's table and record.
        self.conn.execute("DROP TABLE bai_run_claims")
        self.conn.execute("DROP TABLE bai_inbox")
        self.conn.execute("DROP TABLE bai_subscriptions")
        self.conn.execute("DROP TABLE bai_artifact_reuse")
        self.conn.execute("DROP TABLE bai_knowledge")
        self.conn.execute("DROP TABLE bai_artifacts")
        self.conn.execute("DROP TABLE bai_objectives")
        self.conn.execute("DELETE FROM bai_schema_migrations WHERE migration_id>=2")
        self.conn.commit()
        self.assertEqual(migrate(self.conn),6)
        self.assertEqual(first,accept_turn(self.conn,scope(),request()))

    def test_migration_checksum_conflict_blocks_without_mutation(self):
        self.conn.execute("UPDATE bai_schema_migrations SET checksum='tampered'")
        self.conn.commit()
        with self.assertRaises(MigrationError):
            migrate(self.conn)
        self.assertEqual(self.conn.execute("SELECT content FROM legacy_messages").fetchone()[0], "synthetic")

    def test_duplicate_request_same_id_returns_same_run(self):
        first = accept_turn(self.conn, scope(), request())
        other_conn = sqlite3.connect(self.path)
        self.addCleanup(other_conn.close)
        second = accept_turn(other_conn, scope(), request())
        self.assertEqual(first, second)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM bai_turn_requests").fetchone()[0], 1)

    def test_duplicate_key_different_payload_conflicts(self):
        accept_turn(self.conn, scope(), request())
        with self.assertRaises(Conflict) as error:
            accept_turn(self.conn, scope(), request(text="Changed"))
        self.assertEqual(error.exception.status_code, 409)
        with self.assertRaises(Conflict):
            accept_turn(self.conn, scope(permission="p2"), request())

    def test_scope_isolated_request_ids_and_event_access(self):
        first = accept_turn(self.conn, scope(), request())
        other = accept_turn(self.conn, scope(project="separate"), request())
        self.assertNotEqual(first.run_id, other.run_id)
        for wrong in (scope(project="separate"), scope(profile="other"), scope(actor="other"),
                      scope(permission="changed")):
            with self.subTest(scope=wrong), self.assertRaises(ScopeDenied):
                append_event(self.conn, wrong, event(first.run_id))
            with self.assertRaises(ScopeDenied):
                read_events(self.conn, wrong, first.run_id)

    def test_existing_run_identity_bound_once_and_project_cascade(self):
        ref = accept_turn(self.conn, scope(), request(), existing_run_id="existing")
        self.assertEqual(ref.run_id, "existing")
        self.assertEqual(ref, accept_turn(self.conn, scope(), request(),
                                          existing_run_id="existing"))
        with self.assertRaises(Conflict):
            accept_turn(self.conn, scope(), request(), existing_run_id="different")
        with self.assertRaises(Conflict):
            accept_turn(self.conn, scope(), request(key="another"),
                        existing_run_id="existing")
        # Original permission snapshot is provenance, never a new grant.
        self.assertEqual(accepted_ref(self.conn, scope(permission="new"), ref.run_id), ref)
        with self.assertRaises(ScopeDenied):
            accepted_ref(self.conn, scope(project="separate"), ref.run_id)
        self.assertIsNone(accepted_ref(self.conn, scope(), "old-run"))
        append_event(self.conn, scope(), event(ref.run_id))
        self.conn.execute("DELETE FROM projects WHERE id='personal'")
        self.conn.commit()
        self.assertEqual(self.conn.execute("SELECT count(*) FROM bai_turn_requests").fetchone()[0],0)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM bai_run_events").fetchone()[0],0)

    def test_event_sequence_replay_once(self):
        run = accept_turn(self.conn, scope(), request())
        first, second = event(run.run_id), event(run.run_id)
        self.assertEqual(append_event(self.conn, scope(), first), 1)
        self.assertEqual(append_event(self.conn, scope(), second), 2)
        self.assertEqual(append_event(self.conn, scope(), first), 1)
        self.assertEqual([e.seq for e in read_events(self.conn, scope(), run.run_id)], [1, 2])
        resumed = read_events(self.conn, scope(), run.run_id, after=1)
        self.assertEqual([e.event_id for e in resumed], [second.event_id])
        with self.assertRaises(Conflict):
            append_event(self.conn, scope(), first.model_copy(update={"safe_summary":"changed"}))

    def test_event_not_visible_before_caller_transaction_commits(self):
        run = accept_turn(self.conn, scope(), request())
        other = sqlite3.connect(self.path)
        self.addCleanup(other.close)
        self.conn.execute("BEGIN IMMEDIATE")
        append_event(self.conn, scope(), event(run.run_id))
        self.assertEqual(read_events(other, scope(), run.run_id), [])
        self.conn.rollback()
        self.assertEqual(read_events(other, scope(), run.run_id), [])


if __name__ == "__main__":
    unittest.main()
