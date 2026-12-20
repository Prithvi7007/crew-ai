"""Real SQLite approval ledger tests; no MCP/JSON Schema dependencies."""
import os
import sqlite3
import tempfile
import threading
import unittest

from engine_v2 import approval_store as store


DIGEST = "a" * 64


class ApprovalStoreTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("CREATE TABLE projects(id TEXT PRIMARY KEY,settings TEXT NOT NULL)")
        self.db.executemany("INSERT INTO projects VALUES (?,?)",
                            [("p", '{"plugins":["v1"]}'), ("other", '{}')])
        store.schema(self.db)
        store.schema(self.db)
        self.db.commit()

    def pending(self, db=None, **overrides):
        values = dict(run_id="r", project_id="p", operation_id="o",
                      server_id="server", tool_name="write", schema_digest=DIGEST,
                      grant_revision="grant-1", connector_revision="connector-1",
                      arguments={"title": "日本語", "config": {"value": 1, "flag": True}})
        return store.ensure_pending(self.db if db is None else db, **(values | overrides))

    def test_idempotent_additive_and_fully_bound_record(self):
        pending = self.pending()
        self.assertEqual(pending["state"], "pending")
        self.assertEqual(len(pending["digest"]), 64)
        self.assertEqual(len(pending["arguments_digest"]), 64)
        self.assertNotEqual(pending["digest"], pending["arguments_digest"])
        # Canonical object key order is irrelevant; the original stored args
        # are detached from mutable caller dictionaries.
        again = self.pending(arguments={"config": {"flag": True, "value": 1}, "title": "日本語"})
        self.assertEqual(again, pending)
        again["arguments"]["config"]["value"] = 2
        self.assertEqual(store.get(self.db, "r", "p", "o"), pending)
        self.assertEqual(store.list_for_project(self.db, "p"), [pending])
        self.assertEqual(self.db.execute("SELECT settings FROM projects WHERE id='p'").fetchone()[0],
                         '{"plugins":["v1"]}')
        approved = store.decide(self.db, "r", "p", "o", pending["digest"], True)
        self.assertEqual(approved["state"], "approved")
        # Existing approvals can be inspected, never replaced.
        self.assertEqual(self.pending(), approved)
        for changed in ({"server_id": "other"}, {"tool_name": "other"},
                        {"schema_digest": "b" * 64}, {"grant_revision": "grant-2"},
                        {"connector_revision": "connector-2"},
                        {"arguments": {"title": "changed"}},
                        {"arguments": {"title": "日本語", "config": {"value": 1.0, "flag": True}}}):
            with self.subTest(changed=changed), self.assertRaises(store.Conflict):
                self.pending(**changed)
        self.assertEqual(self.pending(), approved)

    def test_scope_and_wrong_digest_fail_closed(self):
        first = self.pending()
        second = self.pending(run_id="r2", operation_id="o")
        third = self.pending(project_id="other", run_id="r3")
        self.assertNotEqual(first["digest"], second["digest"])
        self.assertNotEqual(first["digest"], third["digest"])
        self.assertEqual(first["arguments_digest"], third["arguments_digest"])
        self.assertIsNone(store.get(self.db, "r", "other", "o"))
        self.assertEqual(store.list_for_project(self.db, "other"), [third])
        self.assertEqual(store.list_for_project(self.db, "p", "r2"), [second])
        self.assertEqual(store.list_for_project(self.db, "other", "r2"), [])
        for run, project, operation, digest in (
            ("r2", "p", "o", first["digest"]),
            ("r", "other", "o", first["digest"]),
            ("r", "p", "other", first["digest"]),
            ("r", "p", "o", first["arguments_digest"]),
            ("r", "p", "o", "b" * 64),
        ):
            with self.subTest(run=run, project=project, operation=operation), self.assertRaises(store.Conflict):
                store.decide(self.db, run, project, operation, digest, True)
        self.assertEqual(store.get(self.db, "r", "p", "o")["state"], "pending")
        self.assertEqual(store.get(self.db, "r2", "p", "o")["state"], "pending")

    def test_claim_complete_exactly_once_and_no_replay(self):
        pending = self.pending()
        digest = pending["digest"]
        with self.assertRaises(store.Conflict):
            store.claim(self.db, "r", "p", "o", digest)
        with self.assertRaises(store.Conflict):
            store.complete(self.db, "r", "p", "o", {})
        store.decide(self.db, "r", "p", "o", digest, True)
        with self.assertRaises(store.Conflict):
            store.decide(self.db, "r", "p", "o", digest, True)
        with self.assertRaises(store.Conflict):
            store.claim(self.db, "r", "p", "o", pending["arguments_digest"])
        claimed = store.claim(self.db, "r", "p", "o", digest)
        self.assertEqual(claimed["state"], "in_flight")
        self.assertEqual(self.pending(), claimed)
        with self.assertRaises(store.Conflict):
            store.claim(self.db, "r", "p", "o", digest)
        result = {"content": [{"type": "text", "text": "done"}], "isError": False}
        completed = store.complete(self.db, "r", "p", "o", result)
        self.assertEqual(completed["state"], "completed")
        self.assertEqual(completed["result"], result)
        self.assertEqual(self.pending(), completed)
        with self.assertRaises(store.Conflict):
            store.complete(self.db, "r", "p", "o", {"changed": True})
        with self.assertRaises(store.Conflict):
            store.claim(self.db, "r", "p", "o", digest)
        self.assertEqual(store.mark_unknown(self.db, "r"), 0)

    def test_rejection_and_recovery_are_terminal(self):
        requests = {name: self.pending(operation_id=name) for name in ("pending", "approved", "claimed", "reject")}
        store.decide(self.db, "r", "p", "reject", requests["reject"]["digest"], False)
        for name in ("approved", "claimed"):
            store.decide(self.db, "r", "p", name, requests[name]["digest"], True)
        store.claim(self.db, "r", "p", "claimed", requests["claimed"]["digest"])
        other = self.pending(run_id="other-run")
        self.assertEqual(store.reject_run(self.db, "r"), 2)
        self.assertEqual(store.mark_unknown(self.db, "r"), 1)
        self.assertEqual(store.reject_run(self.db, "r"), 0)
        self.assertEqual(store.mark_unknown(self.db, "r"), 0)
        self.assertEqual(store.get(self.db, "other-run", "p", "o"), other)
        for name, initial in requests.items():
            current = store.get(self.db, "r", "p", name)
            self.assertEqual(current["state"], "unknown" if name == "claimed" else "rejected")
            self.assertEqual(self.pending(operation_id=name), current)
            with self.assertRaises(store.Conflict):
                store.claim(self.db, "r", "p", name, initial["digest"])
            with self.assertRaises(store.Conflict):
                store.decide(self.db, "r", "p", name, initial["digest"], True)
            with self.assertRaises(store.Conflict):
                store.complete(self.db, "r", "p", name, {})

    def test_invalid_scope_arguments_or_decision_do_not_mutate(self):
        cyclic = {}
        cyclic["self"] = cyclic
        for overrides in (
            {"run_id": ""}, {"project_id": "missing"}, {"schema_digest": "bad"},
            {"operation_id": None}, {"connector_revision": ""},
            {"arguments": []}, {"arguments": {"x": float("nan")}},
            {"arguments": {"x": (1, 2)}}, {"arguments": {1: "x"}},
            {"arguments": {"x": "\ud800"}}, {"arguments": cyclic},
        ):
            with self.subTest(overrides=bool(overrides)), self.assertRaises(ValueError):
                self.pending(**overrides)
        self.assertEqual(store.list_for_project(self.db, "p"), [])
        pending = self.pending()
        with self.assertRaises(ValueError):
            store.decide(self.db, "r", "p", "o", pending["digest"], 1)
        self.assertEqual(self.pending(), pending)
        store.decide(self.db, "r", "p", "o", pending["digest"], True)
        store.claim(self.db, "r", "p", "o", pending["digest"])
        with self.assertRaises(ValueError):
            store.complete(self.db, "r", "p", "o", float("inf"))
        self.assertEqual(store.get(self.db, "r", "p", "o")["state"], "in_flight")
        self.assertEqual(store.complete(self.db, "r", "p", "o", None)["state"], "completed")

    def test_caller_owns_transactions_and_project_delete_cascades(self):
        pending = self.pending()
        self.db.rollback()
        self.assertIsNone(store.get(self.db, "r", "p", "o"))
        pending = self.pending()
        self.db.commit()
        store.decide(self.db, "r", "p", "o", pending["digest"], True)
        self.db.rollback()
        self.assertEqual(self.pending(), pending)
        store.decide(self.db, "r", "p", "o", pending["digest"], True)
        self.db.commit()
        store.claim(self.db, "r", "p", "o", pending["digest"])
        self.db.rollback()
        self.assertEqual(self.pending()["state"], "approved")
        self.db.execute("DELETE FROM projects WHERE id='p'")
        self.assertIsNone(store.get(self.db, "r", "p", "o"))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM engine_v2_approvals").fetchone()[0], 0)

    def test_durable_claim_survives_reopen_and_cannot_be_claimed_twice(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "db.sqlite")
            db = sqlite3.connect(path)
            self.addCleanup(db.close)
            db.execute("CREATE TABLE projects(id TEXT PRIMARY KEY)")
            db.execute("INSERT INTO projects VALUES ('p')")
            store.schema(db)
            pending = self.pending(db)
            store.decide(db, "r", "p", "o", pending["digest"], True)
            db.commit()
            db.close()
            barrier = threading.Barrier(2)
            outcomes = []

            def contend():
                local = sqlite3.connect(path, timeout=5)
                try:
                    barrier.wait(timeout=5)
                    store.claim(local, "r", "p", "o", pending["digest"])
                    local.commit()
                    outcomes.append("claimed")
                except store.Conflict:
                    local.rollback()
                    outcomes.append("conflict")
                except Exception as exc:
                    local.rollback()
                    outcomes.append(type(exc).__name__)
                finally:
                    local.close()

            threads = [threading.Thread(target=contend) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
                self.assertFalse(thread.is_alive())
            self.assertCountEqual(outcomes, ["claimed", "conflict"])
            reopened = sqlite3.connect(path)
            self.addCleanup(reopened.close)
            self.assertEqual(self.pending(reopened)["state"], "in_flight")
            self.assertEqual(store.mark_unknown(reopened, "r"), 1)
            reopened.commit()
            reopened.close()
            recovered = sqlite3.connect(path)
            self.addCleanup(recovered.close)
            self.assertEqual(self.pending(recovered)["state"], "unknown")
            with self.assertRaises(store.Conflict):
                store.claim(recovered, "r", "p", "o", pending["digest"])
            recovered.rollback()
            recovered.close()


if __name__ == "__main__":
    unittest.main()
