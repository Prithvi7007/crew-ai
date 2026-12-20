import importlib.util
import unittest

HAS_VALIDATOR = importlib.util.find_spec("jsonschema") is not None

def spec(name, schema=None, **fields):
    return {"name": name, "inputSchema": schema if schema is not None else {"type": "object"}, **fields}

@unittest.skipUnless(HAS_VALIDATOR, "isolated JSON Schema dependency is not installed")
class CatalogTests(unittest.TestCase):
    def catalog(self, server, tools):
        try:
            from engine_v2.catalog import normalize_catalog
        except ImportError as exc:
            self.fail(f"catalog missing: {exc}")
        return normalize_catalog(server, tools)

    def test_full_schemas_survive_without_name_allowlist(self):
        schema = {"type": "object", "$defs": {"Filter": {"type": "object", "properties": {"tags": {"type": "array", "items": {"type": ["string", "null"]}}}}},
                  "properties": {"filter": {"$ref": "#/$defs/Filter"}, "option": {"anyOf": [{"type": "string"}, {"type": "null"}]}}}
        result = self.catalog("server-7", [spec("any.new_tool", schema)])
        self.assertEqual(result.diagnostics, ())
        self.assertEqual(result.tools[0].input_schema, schema)

    def test_identity_stays_stable_but_schema_revision_changes(self):
        a = self.catalog("my-server", [spec("read.file", description="first")]).tools[0]
        b = self.catalog("my-server", [spec("read.file", {"type": "object", "required": ["path"], "properties": {"path": {"type": "string"}}}, description="second")]).tools[0]
        c = self.catalog("my-server", [spec("read.file", description="changed wording")]).tools[0]
        self.assertEqual(a.alias, b.alias)
        self.assertEqual(a.alias, c.alias)
        self.assertEqual(a.schema_digest, c.schema_digest)
        self.assertNotEqual(a.schema_digest, b.schema_digest)
        self.assertIn("read_file", a.alias)

    def test_aliases_do_not_collide_or_depend_on_discovery_order(self):
        inputs = [spec("foo.bar"), spec("foo_bar"), spec("foo-bar"), spec("x" * 100)]
        first = self.catalog("s-a", inputs)
        second = self.catalog("s-a", list(reversed(inputs)))
        aliases = {r.name: r.alias for r in first.tools}
        self.assertEqual(aliases, {r.name: r.alias for r in second.tools})
        self.assertEqual(len(set(aliases.values())), 4)
        self.assertTrue(all(len(alias) <= 64 for alias in aliases.values()))
        self.assertNotEqual(aliases["foo_bar"], self.catalog("s_a", [spec("foo_bar")]).tools[0].alias)

    def test_invalid_and_external_refs_are_reported_not_silently_removed(self):
        catalog = self.catalog("server", [
            spec("valid"), spec("broken", {"type": "not-a-type"}),
            spec("external", {"type": "object", "properties": {"x": {"$ref": "https://example.invalid/schema"}}}),
            spec("missing", {"type": "object", "properties": {"x": {"$ref": "#/$defs/Missing"}}}),
            spec("duplicate"), spec("duplicate")])
        self.assertEqual([tool.name for tool in catalog.tools], ["valid"])
        self.assertEqual({row.name for row in catalog.diagnostics}, {"broken", "external", "missing", "duplicate"})
        reasons = {row.name: row.reason for row in catalog.diagnostics}
        self.assertIn("external", reasons["external"])
        self.assertIn("unresolved", reasons["missing"])
        self.assertIn("duplicate", reasons["duplicate"])

    def test_indirect_external_ref_and_unsafe_output_schema_are_diagnosed(self):
        indirect = {"type": "object", "properties": {"x": {"$ref": "#/x-extra"}},
                    "x-extra": {"$ref": "https://example.invalid/schema"}}
        result = self.catalog("server", [spec("valid"), spec("indirect", indirect),
                                         spec("unsafe_output", outputSchema=indirect)])
        self.assertEqual([r.name for r in result.tools], ["valid"])
        self.assertEqual({d.name for d in result.diagnostics}, {"indirect", "unsafe_output"})
        self.assertTrue(all("external" in d.reason for d in result.diagnostics))

    def test_risk_default_and_annotations(self):
        from engine_v2.catalog import classify_risk
        self.assertEqual(classify_risk(None), "approval_required")
        self.assertEqual(classify_risk({"readOnlyHint": True}), "read")
        self.assertEqual(classify_risk({"readOnlyHint": True, "destructiveHint": True}), "approval_required")
        self.assertEqual(classify_risk({"readOnlyHint": "true"}), "approval_required")
        self.assertEqual(classify_risk(None, "read"), "read")
        self.assertEqual(classify_risk({"readOnlyHint": True}, "approval_required"), "approval_required")
        self.assertEqual(classify_risk({"destructiveHint": True}, "read"), "approval_required")
        self.assertEqual(classify_risk({"readOnlyHint": True}, "invalid"), "approval_required")
