"""Real SQLite tests: no MCP dependencies required."""
import sqlite3
import unittest

DIGEST = "a" * 64
OTHER_DIGEST = "b" * 64

class GrantStoreTests(unittest.TestCase):
    def setUp(self):
        try:
            from engine_v2 import grant_store
        except ImportError as exc:
            self.fail(f"grant store missing: {exc}")
        self.store = grant_store
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, settings TEXT NOT NULL)")
        self.db.executemany("INSERT INTO projects VALUES (?, ?)", [("personal", '{"plugins":["mcp:legacy"]}'), ("other", '{}')])
        self.store.schema(self.db)
        self.store.schema(self.db)

    def review(self, project="personal", connector="epoch1", digest=DIGEST, expected_revision=None):
        return self.store.review(self.db, project_id=project, server_id="server", tool_name="tool",
                                 schema_digest=digest, connector_revision=connector, risk="read",
                                 expected_revision=expected_revision)

    def test_additive_idempotent_storage_and_project_isolation(self):
        grant = self.review()
        self.assertEqual(self.db.execute("SELECT settings FROM projects WHERE id='personal'").fetchone()[0],
                         '{"plugins":["mcp:legacy"]}')
        self.assertEqual(self.store.list_grants(self.db, "personal"), [grant])
        self.assertEqual(self.store.list_grants(self.db, "other"), [])
        self.assertIsNone(self.store.resolve(self.db, "other", "server", "tool", DIGEST, "epoch1"))
        self.assertEqual(self.store.resolve(self.db, "personal", "server", "tool", DIGEST, "epoch1"), grant.review)
        with self.assertRaises(ValueError):
            self.review(project="missing")

    def test_schema_and_connection_revision_are_bound(self):
        self.review()
        self.assertIsNone(self.store.resolve(self.db, "personal", "server", "tool", OTHER_DIGEST, "epoch1"))
        self.assertIsNone(self.store.resolve(self.db, "personal", "server", "tool", DIGEST, "epoch2"))

    def test_review_and_revoke_are_compare_and_swap(self):
        first = self.review()
        with self.assertRaises(self.store.Conflict):
            self.review()
        with self.assertRaises(self.store.Conflict):
            self.review(expected_revision="stale")
        second = self.review(expected_revision=first.review.revision, connector="epoch2")
        self.assertNotEqual(first.review.revision, second.review.revision)
        with self.assertRaises(self.store.Conflict):
            self.store.revoke(self.db, "personal", "server", "tool", first.review.revision)
        revoked = self.store.revoke(self.db, "personal", "server", "tool", second.review.revision)
        self.assertFalse(revoked.review.active)
        self.assertNotEqual(second.review.revision, revoked.review.revision)
        self.assertIsNone(self.store.resolve(self.db, "personal", "server", "tool", DIGEST, "epoch2"))

    def test_invalid_risk_digest_or_scope_rejected(self):
        for overrides in [{"risk": "maybe"}, {"schema_digest": "bad"}, {"project_id": ""}, {"connector_revision": ""},
                          {"risk_override": "approval_required"}]:
            values = dict(project_id="personal", server_id="server", tool_name="tool", schema_digest=DIGEST,
                          connector_revision="epoch1", risk="read")
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self.store.review(self.db, **(values | overrides))
        self.assertEqual(self.store.list_grants(self.db, "personal"), [])

    def test_project_delete_cascades(self):
        self.review(project="other")
        self.db.execute("DELETE FROM projects WHERE id='other'")
        self.assertEqual(self.store.list_grants(self.db, "other"), [])
