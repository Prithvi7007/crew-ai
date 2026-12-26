import importlib.util
import unittest

HAS_SCHEMA = importlib.util.find_spec("jsonschema") is not None

@unittest.skipUnless(HAS_SCHEMA, "isolated JSON Schema dependency is not installed")
class ExposureTests(unittest.TestCase):
    def setUp(self):
        try:
            from engine_v2 import exposure
        except ImportError as exc:
            self.fail(f"exposure policy missing: {exc}")
        self.exposure = exposure
        from engine_v2.catalog import normalize_catalog
        from engine_v2.registry import GrantedTool, RegistryView
        from engine_v2.grant_types import ReviewedGrant
        self.RegistryView = RegistryView
        catalog = normalize_catalog("connector", [
            {"name":"weather", "description":"weather forecast for Paris", "inputSchema":{"type":"object"}},
            {"name":"repo_status","description":"inspect repository status", "inputSchema":{"type":"object"}},
            {"name":"oversize","description":"data " + "界"*2000, "inputSchema":{"type":"object"}},
        ])
        self.tools = tuple(GrantedTool(record, ReviewedGrant("p", "connector", record.name,
                                    record.schema_digest, record.risk, "rev"), "epoch") for record in catalog.tools)
        self.view = RegistryView(self.tools, ())
        self.names = {g.tool.name:g.tool.alias for g in self.tools}

    def test_all_granted_tools_fit_without_meta_tool(self):
        result = self.exposure.select(self.view, "repo status", 30_000)
        self.assertEqual(set(result.selected_aliases), set(self.names.values()))
        self.assertFalse(result.search_available)
        self.assertEqual(result.hidden_count, 0)
        self.assertEqual(result.serialized_bytes, self.exposure.schema_bytes(result.schemas))
        self.assertEqual(len(result.schemas), 3)

    def test_overflow_preserves_budget_and_prioritizes_semantic_or_lexical(self):
        meta_cost = self.exposure.schema_bytes([self.exposure.SEARCH_SCHEMA])
        single = max(self.exposure.schema_bytes([self.exposure.model_schema(g)]) for g in self.tools[:2])
        budget = meta_cost + single
        result = self.exposure.select(self.view, "repo status", budget)
        self.assertEqual(result.selected_aliases, (self.names["repo_status"],))
        self.assertTrue(result.search_available)
        self.assertEqual(result.hidden_count, 2)
        self.assertLessEqual(result.serialized_bytes, budget)
        semantic = self.exposure.select(self.view, "repo status", budget,
                                        semantic_scores={self.names["weather"]: 0.9, self.names["repo_status"]: 0.1})
        self.assertEqual(semantic.selected_aliases, (self.names["weather"],))

    def test_search_cannot_expose_hidden_ungranted_tool_or_oversize_schema(self):
        # Search uses the project-filtered registry, not the original connector list.
        filtered = self.RegistryView((self.tools[0], self.tools[2]), ())
        result = self.exposure.search(filtered, "repo status", 600)
        self.assertNotIn(self.names["repo_status"], result.selected_aliases)
        self.assertNotIn(self.names["oversize"], result.selected_aliases)
        self.assertFalse(result.search_available)
        self.assertLessEqual(result.serialized_bytes, 600)

    def test_no_arbitrary_count_ceiling_and_explicit_zero_budget(self):
        from engine_v2.catalog import normalize_catalog
        from engine_v2.registry import GrantedTool
        from engine_v2.grant_types import ReviewedGrant
        catalog = normalize_catalog("big", [{"name":f"tool_{i}", "inputSchema":{"type":"object"}} for i in range(150)])
        view = self.RegistryView(tuple(GrantedTool(t, ReviewedGrant("p", "big", t.name,
                                 t.schema_digest, t.risk, "rev"), "epoch") for t in catalog.tools), ())
        self.assertEqual(len(self.exposure.select(view, "", 1_000_000).selected_aliases), 150)
        zero = self.exposure.select(view, "", 0)
        self.assertEqual((zero.schemas, zero.serialized_bytes, zero.search_available), ((), 0, False))
        self.assertEqual(zero.hidden_count, 150)

    def test_context_budget_requires_policy_ratio_and_verified_remaining_tokens(self):
        self.assertEqual(self.exposure.context_schema_budget(1000, fraction=.25, bytes_per_token=3), 750)
        for invalid in [-.1, 1.1, float("nan")]:
            with self.assertRaises(ValueError):
                self.exposure.context_schema_budget(1000, fraction=invalid, bytes_per_token=3)

    def test_progressive_schema_budget_keeps_exact_tool_and_discovery(self):
        from engine_v2.catalog import normalize_catalog
        from engine_v2.registry import GrantedTool
        from engine_v2.grant_types import ReviewedGrant
        catalog = normalize_catalog("large", [
            {"name": f"tool_{i}", "description": "Capability " + "details " * 60,
             "inputSchema": {"type": "object"}} for i in range(185)])
        view = self.RegistryView(tuple(GrantedTool(t, ReviewedGrant("p", "large", t.name,
                                 t.schema_digest, t.risk, "rev"), "epoch") for t in catalog.tools), ())
        target = next(g.tool.alias for g in view.tools if g.tool.name == "tool_184")
        full = self.exposure.select(view, target, 1_000_000)
        first = self.exposure.select(view, target, 1_000_000, prompt_bytes=4000)
        self.assertIn(target, first.selected_aliases)
        self.assertTrue(first.search_available)
        self.assertLess(first.serialized_bytes, full.serialized_bytes / 10)
        self.assertEqual(first.hidden_count + len(first.selected_aliases), 185)
        # A new discovery query can expose any reviewed tool, not just the original shortlist.
        hidden = next(g.tool.alias for g in view.tools if g.tool.alias not in first.selected_aliases)
        self.assertIn(hidden, self.exposure.select(view, hidden, 1_000_000,
                                                   prompt_bytes=4000).selected_aliases)
        self.assertEqual(len(self.exposure.select(view, target, 1_000_000,
                                                   prompt_bytes=1_000_000).selected_aliases), 185)
        self.assertEqual(self.exposure.select(view, target, 0, prompt_bytes=4000).schemas, ())

    def test_progressive_budget_preserves_top_ranked_skill_protocol(self):
        target=self.names["repo_status"]
        hint="Use exact verified identity from a prior read before requesting write approval."
        result=self.exposure.select(self.view,target,30000,prompt_bytes=1,
                                    skill_hints={target:hint})
        self.assertIn(target,result.selected_aliases)
        self.assertIn(target,result.hinted_aliases)
        self.assertTrue(result.search_available)
        self.assertIn(hint,next(s["function"]["description"] for s in result.schemas
                                if s["function"]["name"]==target))
