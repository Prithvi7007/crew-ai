import unittest
from unittest.mock import patch
import os
import mcp_preflight

class PreflightTests(unittest.TestCase):
    def test_optional_empty(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(mcp_preflight.inspect()["ok"])

    def test_required_empty(self):
        with patch.dict(os.environ, {}, clear=True):
            result = mcp_preflight.inspect(True, True)
            self.assertFalse(result["ok"])
            self.assertEqual(len(result["errors"]), 2)

    def test_malformed_redacted(self):
        with patch.dict(os.environ, {"CREW_MCP_REGISTRY_JSON": "private-value"}, clear=True):
            result = mcp_preflight.inspect()
            self.assertFalse(result["ok"])
            self.assertNotIn("private-value", str(result))

    def test_missing_write_credentials(self):
        with patch.dict(os.environ, {"CREW_MCP_WRITE_CATALOG_JSON": '{"grants":[{}]}'}, clear=True):
            with patch("mcp_write.grants", return_value={}):
                self.assertIn("write credential unavailable", mcp_preflight.inspect()["errors"])

if __name__ == "__main__":
    unittest.main()
