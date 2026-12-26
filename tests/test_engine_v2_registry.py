import importlib.util
import sqlite3
import unittest
from dataclasses import replace
from types import SimpleNamespace

HAS_SCHEMA = importlib.util.find_spec("jsonschema") is not None

@unittest.skipUnless(HAS_SCHEMA, "isolated JSON Schema dependency is not installed")
class RegistryTests(unittest.TestCase):
    def setUp(self):
        from engine_v2.catalog import normalize_catalog
        from engine_v2 import grant_store
        try:
            from engine_v2.registry import ConnectorCatalog
            from engine_v2.migration import LegacyReadBinding
        except ImportError as exc:
            self.fail(f"registry or migration missing: {exc}")
        self.store = grant_store
        self.ConnectorCatalog = ConnectorCatalog
        self.LegacyReadBinding = LegacyReadBinding
        self.catalog = normalize_catalog("connector", [
            {"name": "read", "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}},
            {"name": "unknown", "inputSchema": {"type": "object"}},
        ])
        self.read, self.unknown = self.catalog.tools
        self.snapshot = ConnectorCatalog("connector", "epoch", self.catalog)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, settings TEXT)")
        self.db.executemany("INSERT INTO projects VALUES (?,?)", [("a", '{"plugins":["mcp:key"]}'), ("b", "{}")])
        grant_store.schema(self.db)

    def reviewed(self, tool=None, project="a", epoch="epoch", risk=None):
        tool = tool or self.read
        return self.store.review(self.db, project_id=project, server_id=tool.server_id,
                                 tool_name=tool.name, connector_revision=epoch,
                                 schema_digest=tool.schema_digest, risk=risk or tool.risk)

    def test_registry_only_offers_matching_active_reviewed_grants(self):
        from engine_v2.registry import available
        self.reviewed(project="b")
        self.assertEqual(available(self.db, "a", [self.snapshot]).tools, ())
        reviewed = self.reviewed()
        self.assertEqual([g.tool.name for g in available(self.db, "a", [self.snapshot]).tools], ["read"])
        self.store.revoke(self.db, "a", "connector", "read", reviewed.review.revision)
        self.assertEqual(available(self.db, "a", [self.snapshot]).tools, ())

    def test_stale_epoch_changed_risk_missing_tool_and_duplicate_catalog_are_excluded(self):
        from engine_v2.registry import available
        self.reviewed()
        stale = replace(self.snapshot, connection_revision="new")
        self.assertEqual(available(self.db, "a", [stale]).tools, ())
        changed = replace(self.read, annotations=None)
        altered = replace(self.snapshot, catalog=replace(self.catalog, tools=(changed, self.unknown)))
        self.assertEqual(available(self.db, "a", [altered]).tools, ())
        self.assertEqual(available(self.db, "a", [self.snapshot, self.snapshot]).tools, ())
        view = available(self.db, "a", [])
        self.assertTrue(any(d.name == "read" for d in view.diagnostics))

    def test_review_projection_matches_runtime_for_overrides_and_drift(self):
        from engine_v2.registry import available, review_state
        from engine_v2.authorization import authorize

        status = self.unknown
        bound = self.store.review(self.db, project_id="a", server_id=status.server_id,
                                  tool_name=status.name, connector_revision="epoch",
                                  schema_digest=status.schema_digest, risk="read",
                                  risk_override="read")
        self.assertEqual(status.risk, "approval_required")
        self.assertEqual(review_state(status, "epoch", bound), ("reviewed", "read"))
        offered = available(self.db, "a", [self.snapshot]).tools
        self.assertEqual([(g.tool.name, g.grant.risk) for g in offered], [(status.name, "read")])
        self.assertEqual(authorize(status, bound.review, {}, project_id="a",
                                   operation_id="one").status, "read_allowed")

        for changed, revision in [
            (status, "stale"),
            (replace(status, schema_digest="b"*64), "epoch"),
            (replace(status, annotations={"destructiveHint": True}), "epoch"),
            (replace(status, annotations={"readOnlyHint": "true"}), "epoch"),
        ]:
            with self.subTest(changed=changed.annotations, revision=revision):
                self.assertEqual(review_state(changed, revision, bound),
                                 ("review_required", "approval_required"))
        self.assertEqual(review_state(status, "epoch", None), ("unreviewed", "approval_required"))
        self.assertEqual(available(self.db, "b", [self.snapshot]).tools, ())
        revoked = self.store.revoke(self.db, "a", status.server_id, status.name, bound.review.revision)
        self.assertEqual(review_state(status, "epoch", revoked), ("revoked", "approval_required"))
        self.assertEqual(available(self.db, "a", [self.snapshot]).tools, ())

        strict = self.store.review(self.db, project_id="a", server_id=self.read.server_id,
                                   tool_name=self.read.name, connector_revision="epoch",
                                   schema_digest=self.read.schema_digest, risk="approval_required",
                                   risk_override="approval_required")
        self.assertEqual(review_state(self.read, "epoch", strict), ("reviewed", "approval_required"))
        self.assertEqual([(g.tool.name, g.grant.risk) for g in available(self.db, "a", [self.snapshot]).tools],
                         [(self.read.name, "approval_required")])

    def test_approval_required_tool_only_offered_after_exact_review(self):
        from engine_v2.registry import available
        self.reviewed(self.unknown)
        result = available(self.db, "a", [self.snapshot])
        self.assertEqual([(g.tool.name, g.grant.risk) for g in result.tools], [("unknown", "approval_required")])

    def test_preview_is_read_only_and_requires_matching_project_owner(self):
        from engine_v2.migration import preview
        old = self.LegacyReadBinding("mcp:key", "connector", "read", self.read.schema_digest, "epoch", "direct", "a")
        before = self.db.total_changes
        def run(binding):
            return preview("a", ["mcp:key", "mcp:missing", "web"], [binding], [self.snapshot])
        result = run(old)
        self.assertEqual([(r.legacy_key,r.status) for r in result],
                         [("mcp:key", "eligible_for_review"), ("mcp:missing", "unmapped")])
        self.assertEqual(run(replace(old, review_project_id="b"))[0].status, "unmapped")
        self.assertEqual(run(replace(old, connection_revision="previous"))[0].status, "review_required")
        self.assertEqual(run(replace(old, schema_digest="b"*64))[0].status, "review_required")
        unknown = replace(old, tool_name="unknown", schema_digest=self.unknown.schema_digest)
        self.assertEqual(run(unknown)[0].status, "review_required")
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(self.store.list_grants(self.db, "a"), [])
        self.assertEqual(self.db.execute("SELECT settings FROM projects WHERE id='a'").fetchone()[0],
                         '{"plugins":["mcp:key"]}')

    def test_real_v1_descriptor_shape_is_exact_and_credentials_not_copied(self):
        from engine_v2.migration import collect_legacy_reads, preview
        from engine_v2.catalog import canonical_digest
        endpoint = "https://example.invalid/mcp"
        fp = canonical_digest({"connection":"epoch","endpoint":endpoint,"tool":"revision","review":"review1"})
        key = f"mcp:connector:read:{fp[:20]}"
        descriptor = {"key": key, "digest":fp, "server_id": "connector", "tool_name": "read", "parameters": self.read.input_schema}
        server = SimpleNamespace(id="connector", direct=True, epoch="epoch", tools=(descriptor,))
        record = {"id": "connector", "epoch": "epoch", "endpoint":endpoint, "token": "SECRET",
                  "tools": [{"name": "read", "fingerprint": "revision", "read_allowed": True}],
                  "reviews": {"read": {"mode": "read", "project": "a", "fingerprint": "revision", "epoch":"review1"}}}
        bindings = collect_legacy_reads([descriptor], {"connector": server}, [record])
        self.assertEqual(bindings[0].review_project_id, "a")
        self.assertNotIn("SECRET", repr(bindings))
        self.assertEqual(preview("b", [key], bindings, [self.snapshot])[0].status, "unmapped")
        self.assertEqual(collect_legacy_reads([descriptor | {"parameters": {"type":"object","required":["x"]}}],
                                                  {"connector": server}, [record]), [])
        changed_review = record | {"reviews":{"read": record["reviews"]["read"] | {"project":"b","epoch":"review2"}}}
        self.assertEqual(collect_legacy_reads([descriptor], {"connector":server}, [changed_review]), [])

    def test_write_grants_require_new_review_without_leaking_scope_or_token(self):
        from engine_v2.migration import collect_legacy_writes, preview
        raw = {"write-id": SimpleNamespace(project_id="a", tool_name="change", direct_id="connector",
                                             fixed_arguments={"repository": "PRIVATE"}, token="SECRET"),
               "other-id": SimpleNamespace(project_id="b", tool_name="change", direct_id=None,
                                             fixed_arguments={}, token="OTHER-SECRET")}
        writes = collect_legacy_writes(raw)
        report = preview("a", [], [], [self.snapshot], legacy_writes=writes)
        self.assertEqual([(row.legacy_key, row.status) for row in report], [("write-id", "review_required")])
        self.assertNotIn("PRIVATE", repr(report))
        self.assertNotIn("SECRET", repr(writes))

    def test_explicit_review_pins_current_identity_schema_epoch_and_risk(self):
        from engine_v2.registry import review_tool, available
        request = dict(project_id="a", server_id="connector", tool_name="unknown",
                       schema_digest=self.unknown.schema_digest, connection_revision="epoch",
                       expected_risk="approval_required")
        for invalid in [{"schema_digest":"bad"}, {"connection_revision":"stale"},
                        {"expected_risk":"read"}, {"tool_name":"missing"}]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                review_tool(self.db, [self.snapshot], **(request | invalid))
        self.assertEqual(self.store.list_grants(self.db, "a"), [])
        bound = review_tool(self.db, [self.snapshot], **request)
        self.assertEqual(bound.review.risk, "approval_required")
        self.assertEqual(available(self.db, "a", [self.snapshot]).tools[0].grant, bound.review)

    def test_corrupted_schema_does_not_hide_valid_sibling(self):
        from engine_v2.registry import available
        self.reviewed(self.unknown)
        self.read.input_schema["bad"] = float("nan")
        view = available(self.db, "a", [self.snapshot])
        self.assertEqual([row.tool.name for row in view.tools], ["unknown"])
        self.assertTrue(any(d.name == "read" and "invalid" in d.reason for d in view.diagnostics))


    def test_sync_new_tool_is_not_granted_and_contract_drift_only_invalidates_changed_tool(self):
        from engine_v2.registry import available,index_catalogs,review_tools
        from engine_v2.catalog import canonical_digest,normalize_catalog
        wire={self.read.name:canonical_digest({"wire":"original"}),self.unknown.name:canonical_digest({"wire":"mutation"})}
        current=replace(self.snapshot,wire_digests=wire)
        live,_=index_catalogs([current])
        def request(tool):
            return dict(tool_name=tool.name,schema_digest=tool.schema_digest,
                        connection_revision=live[(tool.server_id,tool.name)][1],expected_risk=tool.risk)
        # Tool discovery itself is not permission. Batch grants selected read
        # and write-proposal capabilities to this project only.
        self.assertEqual(available(self.db,"a",[current]).tools,())
        records=review_tools(self.db,[current],project_id="a",server_id="connector",tools=[request(self.read),request(self.unknown)])
        self.assertEqual(len(records),2)
        self.assertEqual([g.tool.name for g in available(self.db,"a",[current]).tools],["read","unknown"])
        self.assertEqual(available(self.db,"b",[current]).tools,())
        added=normalize_catalog("connector",[{"name":"new","inputSchema":{"type":"object"},"annotations":{"readOnlyHint":True}}]).tools[0]
        synced=replace(current,catalog=replace(self.catalog,tools=(*self.catalog.tools,added)),
                       wire_digests=wire|{"new":"c"*64})
        self.assertEqual([g.tool.name for g in available(self.db,"a",[synced]).tools],["read","unknown"])
        # Same input schema and risk, but different wire metadata/output
        # contract across sessions: the prior exact read grant is denied.
        changed=replace(synced,wire_digests=synced.wire_digests|{"read":"e"*64})
        self.assertEqual([g.tool.name for g in available(self.db,"a",[changed]).tools],["unknown"])
        with self.assertRaises(ValueError):
            review_tools(self.db,[changed],project_id="a",server_id="connector",tools=[request(self.read)])
