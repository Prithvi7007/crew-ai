import importlib.util
import unittest
from dataclasses import replace

HAS_VALIDATOR = importlib.util.find_spec("jsonschema") is not None


@unittest.skipUnless(HAS_VALIDATOR, "isolated JSON Schema dependency is not installed")
class AuthorizationTests(unittest.TestCase):
    def setUp(self):
        from engine_v2.catalog import normalize_catalog
        try:
            from engine_v2.authorization import ReviewedGrant
        except ImportError as exc:
            self.fail(f"authorization boundary missing: {exc}")
        self.schema = {"type": "object", "additionalProperties": False,
                       "required": ["values"], "properties": {"values": {"type": "array", "items": {"type": ["string", "null"]}}}}
        self.tool = normalize_catalog("server", [{"name": "anything", "inputSchema": self.schema,
                                                   "annotations": {"readOnlyHint": True}}]).tools[0]
        self.grant = ReviewedGrant(project_id="p1", server_id="server", tool_name="anything",
                                   schema_digest=self.tool.schema_digest, risk="read", revision="r1")
        self.args = {"values": ["a", None]}

    def decide(self, tool=None, grant=None, args=None, approval=None, project="p1", operation="operation-1"):
        from engine_v2.authorization import authorize
        return authorize(tool or self.tool, grant, self.args if args is None else args, approval,
                         project_id=project, operation_id=operation)

    def test_annotation_does_not_grant_access(self):
        self.assertEqual(self.decide().status, "denied")
        self.assertEqual(self.decide(grant=replace(self.grant, active=False)).status, "denied")
        self.assertEqual(self.decide(grant=self.grant, project="p2").status, "denied")
        self.assertEqual(self.decide(grant=self.grant).status, "read_allowed")

    def test_changed_schema_or_identity_invalidates_review(self):
        from engine_v2.catalog import normalize_catalog
        changed = normalize_catalog("server", [{"name": "anything", "inputSchema": {"type": "object"},
                                                  "annotations": {"readOnlyHint": True}}]).tools[0]
        self.assertEqual(self.decide(tool=changed, grant=self.grant).status, "denied")
        self.assertEqual(self.decide(grant=replace(self.grant, tool_name="other")).status, "denied")
        self.tool.input_schema["properties"]["values"]["items"]["type"] = "integer"
        self.assertEqual(self.decide(grant=self.grant).status, "denied")

    def test_full_schema_and_strict_json_arguments(self):
        for args in [{"values": [1]}, {"values": ["a"], "extra": 1}, {},
                     {"values": ("a",)}, {"values": [float("nan")]}, {1: "value"}]:
            with self.subTest(args=args):
                self.assertEqual(self.decide(grant=self.grant, args=args).status, "denied")

    def test_changed_risk_requires_review(self):
        tool = replace(self.tool, annotations={"readOnlyHint": True, "destructiveHint": True})
        self.assertEqual(self.decide(tool=tool, grant=self.grant).status, "denied")

    def test_unknown_risk_needs_approval_unless_operator_overrides(self):
        unknown = replace(self.tool, annotations=None)
        grant = replace(self.grant, risk="approval_required")
        self.assertEqual(self.decide(tool=unknown, grant=grant).status, "approval_required")
        self.assertEqual(self.decide(tool=unknown, grant=self.grant).status, "denied")
        override = replace(self.grant, risk_override="read")
        self.assertEqual(self.decide(tool=unknown, grant=override).status, "read_allowed")

    def test_exact_approval_is_only_ready_for_atomic_claim(self):
        from engine_v2.authorization import ApprovalReceipt
        from engine_v2.catalog import canonical_digest
        tool = replace(self.tool, annotations=None)
        grant = replace(self.grant, risk="approval_required")
        receipt = ApprovalReceipt(project_id="p1", server_id="server", tool_name="anything",
                                  schema_digest=tool.schema_digest, grant_revision="r1",
                                  arguments_digest=canonical_digest(self.args), operation_id="operation-1",
                                  state="approved")
        self.assertEqual(self.decide(tool=tool, grant=grant, approval=receipt).status, "ready_for_atomic_claim")
        for mismatch in [replace(receipt, project_id="p2"), replace(receipt, server_id="other"),
                         replace(receipt, tool_name="else"), replace(receipt, schema_digest="changed"),
                         replace(receipt, grant_revision="old"), replace(receipt, operation_id="different"),
                         replace(receipt, state="rejected"), replace(receipt, state="consumed"),
                         replace(receipt, arguments_digest="other")]:
            with self.subTest(receipt=mismatch):
                self.assertEqual(self.decide(tool=tool, grant=grant, approval=mismatch).status, "approval_required")
        self.assertEqual(self.decide(tool=tool, grant=grant, approval=receipt, args={"values": ["b"]}).status,
                         "approval_required")
        self.assertEqual(self.decide(tool=tool, grant=grant, approval=receipt, operation="operation-2").status,
                         "approval_required")
