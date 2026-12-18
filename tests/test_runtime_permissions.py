"""tests/test_runtime_permissions.py — unit tests for runtime_permissions v0.12."""
import unittest
from types import SimpleNamespace

from runtime_permissions import PermissionDecision, decide

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _decl(name="run_python", grant="python", adapter="isolated_python", frozen_scope=None):
    return SimpleNamespace(name=name, grant=grant, adapter=adapter, frozen_scope=frozen_scope)

def _plugin(key, digest):
    return SimpleNamespace(key=key, digest=digest)

_DEFAULT = object()

def _base(name="run_python", offered=None, grants=None, decl=_DEFAULT, live=None,
          frozen_plugins=(), live_plugins=(), frozen_scope=()):
    kw: dict = {
        "offered_names": offered if offered is not None else [name],
        "frozen_grants": grants if grants is not None else ["python"],
        "live_grants": live if live is not None else grants if grants is not None else ["python"],
        "declaration": decl if decl is not _DEFAULT else _decl(name=name),
        "frozen_plugins": frozen_plugins,
        "live_plugins": live_plugins,
        "frozen_scope": frozen_scope,
    }
    return decide(name, **kw)

# ---------------------------------------------------------------------------
# Tests: built-in allowed
# ---------------------------------------------------------------------------

class TestBuiltinsAllowed(unittest.TestCase):
    def test_python_allowed(self):
        d = _base()
        self.assertTrue(d.allowed)
        self.assertEqual(d.reason, "allowed")

    def test_github_read_allowed_with_scope(self):
        d = _base(
            name="github_read",
            decl=_decl(name="github_read", grant="github", adapter="github_read", frozen_scope="github_repos"),
            grants=["github"],
            frozen_scope=["repo1"],
        )
        self.assertTrue(d.allowed)

    def test_search_allowed(self):
        d = _base(
            name="search_web",
            decl=_decl(name="search_web", grant="web", adapter="search"),
            grants=["web"],
        )
        self.assertTrue(d.allowed)


# ---------------------------------------------------------------------------
# Tests: unknown / disabled / not offered
# ---------------------------------------------------------------------------

class TestDeniedCapabilities(unittest.TestCase):
    def test_unknown_name_not_offered(self):
        d = _base(name="unknown_tool", offered=["run_python"], decl=None)
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason, "no_declaration")

    def test_not_offered(self):
        d = _base(offered=["other_tool"])
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason, "not_offered")

    def test_grant_not_frozen(self):
        d = _base(grants=[])
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason, "grant_not_frozen")

    def test_revocation_removes_grant(self):
        d = _base(grants=["python"], live=["other_grant"])
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason, "grant_revoked")


# ---------------------------------------------------------------------------
# Tests: missing / malformed declaration
# ---------------------------------------------------------------------------

class TestDeclarationValidation(unittest.TestCase):
    def test_missing_declaration(self):
        d = _base(decl=None)
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason, "no_declaration")

    def test_name_mismatch(self):
        d = _base(decl=_decl(name="wrong_name"))
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason, "declaration_name_mismatch")

    def test_empty_grant(self):
        d = _base(decl=_decl(grant=""))
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason, "empty_grant")

    def test_unsupported_adapter(self):
        d = _base(decl=_decl(adapter="remote_exec"))
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason, "unsupported_adapter")

    def test_malformed_declaration_no_attributes(self):
        d = _base(decl=object())
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason, "malformed_declaration")


# ---------------------------------------------------------------------------
# Tests: scoped grant without scope
# ---------------------------------------------------------------------------

class TestScopedGrant(unittest.TestCase):
    def test_empty_frozen_scope_denied(self):
        d = _base(
            name="github_read",
            decl=_decl(name="github_read", grant="github", adapter="github_read", frozen_scope="github_repos"),
            grants=["github"],
            frozen_scope=[],
        )
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason, "empty_frozen_scope")


# ---------------------------------------------------------------------------
# Tests: custom plugin grant resolution
# ---------------------------------------------------------------------------

class TestCustomPluginGrants(unittest.TestCase):
    CUSTOM_DECL = _decl(name="plugin_my_tool_abc12345", grant="my-plugin@1", adapter="isolated_python")

    def test_custom_digest_match(self):
        frozen = [_plugin("my-plugin@1", "abc12345deadbeef")]
        live = [_plugin("my-plugin@1", "abc12345deadbeef")]
        d = _base(
            name="plugin_my_tool_abc12345",
            decl=self.CUSTOM_DECL,
            grants=["my-plugin@1"],
            frozen_plugins=frozen,
            live_plugins=live,
        )
        self.assertTrue(d.allowed)

    def test_custom_stale_digest(self):
        frozen = [_plugin("my-plugin@1", "old_digest")]
        live = [_plugin("my-plugin@1", "new_digest")]
        d = _base(
            name="plugin_my_tool_abc12345",
            decl=self.CUSTOM_DECL,
            grants=["my-plugin@1"],
            frozen_plugins=frozen,
            live_plugins=live,
        )
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason, "digest_mismatch")

    def test_custom_live_plugin_missing(self):
        frozen = [_plugin("my-plugin@1", "abc123")]
        d = _base(
            name="plugin_my_tool_abc12345",
            decl=self.CUSTOM_DECL,
            grants=["my-plugin@1"],
            frozen_plugins=frozen,
            live_plugins=[],
        )
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason, "live_plugin_missing")

    def test_custom_frozen_plugin_missing(self):
        live = [_plugin("my-plugin@1", "abc123")]
        d = _base(
            name="plugin_my_tool_abc12345",
            decl=self.CUSTOM_DECL,
            grants=["my-plugin@1"],
            frozen_plugins=[],
            live_plugins=live,
        )
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason, "frozen_plugin_missing_or_ambiguous")

    def test_custom_duplicate_live(self):
        frozen = [_plugin("my-plugin@1", "abc123")]
        live = [_plugin("my-plugin@1", "abc123"), _plugin("my-plugin@1", "abc123")]
        d = _base(
            name="plugin_my_tool_abc12345",
            decl=self.CUSTOM_DECL,
            grants=["my-plugin@1"],
            frozen_plugins=frozen,
            live_plugins=live,
        )
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason, "live_plugin_duplicate")

    def test_custom_empty_frozen_digest(self):
        frozen = [_plugin("my-plugin@1", "")]
        live = [_plugin("my-plugin@1", "")]
        d = _base(
            name="plugin_my_tool_abc12345",
            decl=self.CUSTOM_DECL,
            grants=["my-plugin@1"],
            frozen_plugins=frozen,
            live_plugins=live,
        )
        self.assertFalse(d.allowed)
        self.assertEqual(d.reason, "empty_frozen_digest")

    def test_custom_does_not_mistake_builtins(self):
        """Builtin grants bypass plugin resolution entirely."""
        d = _base(decl=_decl(grant="python", adapter="isolated_python"))
        self.assertTrue(d.allowed)


# ---------------------------------------------------------------------------
# Tests: reason codes are stable and do not echo sensitive data
# ---------------------------------------------------------------------------

class TestReasonCodes(unittest.TestCase):
    def test_no_sensitive_data_in_reasons(self):
        denied = _base(grants=[], name="run_python", decl=_decl(name="run_python"))
        self.assertFalse(denied.allowed)
        self.assertNotIn("secret", denied.reason)
        # Reason should be a short machine-readable token
        self.assertLess(len(denied.reason), 50)


if __name__ == "__main__":
    unittest.main()


class TestAdversarialChecks(unittest.TestCase):
    def test_revoked_custom_even_with_matching_digest(self):
        d = _decl("plugin_example", "example@1", "isolated_python")
        record = {"key": "example@1", "digest": "same"}
        result = _base("plugin_example", grants=["example@1"], live=[], decl=d,
                       frozen_plugins=[record], live_plugins=[record])
        self.assertEqual(result, PermissionDecision(False, "grant_revoked"))

    def test_malformed_duplicate_does_not_disappear(self):
        d = _decl("plugin_example", "example@1", "isolated_python")
        record = {"key": "example@1", "digest": "same"}
        result = _base("plugin_example", grants=["example@1"], decl=d,
                       frozen_plugins=[record], live_plugins=[record, {"key": "example@1"}])
        self.assertFalse(result.allowed)

    def test_bad_grant_shape_and_adapter(self):
        self.assertFalse(_base(grants="python").allowed)
        self.assertFalse(_base(decl=_decl(adapter=[])).allowed)
        self.assertFalse(_base(decl=_decl(adapter="search")).allowed)

    def test_github_missing_or_malformed_scope(self):
        d = _decl("github_read", "github", "github_read")
        self.assertFalse(_base("github_read", grants=["github"], decl=d).allowed)
        d.frozen_scope = "github_repos"
        self.assertFalse(_base("github_read", grants=["github"], decl=d, frozen_scope="repo").allowed)
