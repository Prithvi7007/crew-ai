"""Actual M3 tool selection/synthesis with isolated synthetic MCP fixtures.

Covers the four newly catalogued integrations. This tests unchanged graph,
review, dispatch and guidance activation, not live vendor connectivity.
A separate real connector gate must establish live schemas and availability.
"""
import asyncio
import hashlib
import json
import sys
from pathlib import Path
import native_mcp_skill_live_gate as gate

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_SHA = "c242803e1404225fe0c235ebbd0cc2dd81b1ade86e9b4f9607a54a95a2836ef1"
CATALOGS = gate.CATALOGS + [
    ("docling", [gate.tool("list_cached_documents", "List documents in the Docling local cache, without changing them.", ())]),
    ("microsoft-learn", [gate.tool("microsoft_docs_search", "Search official Microsoft Learn documentation using a natural-language query.", ("query",))]),
    ("bat-analytics", [gate.tool("get_capabilities", "Return available BAT Analytics runtime capabilities; do not create a session.", (), False)]),
    ("n8n", [gate.tool("search_workflows", "Find n8n workflows matching a query and read their active state.", ("query",), False),
              gate.tool("execute_workflow", "Execute an n8n workflow by ID.", ("workflow_id",), False)]),
]


def fixture(sid, name, args):
    if (sid, name) == ("docling", "list_cached_documents"):
        assert args == {}
        return {"documents": [{"name": "Cypress inventory"}, {"name": "Juniper handbook"}]}
    if (sid, name) == ("microsoft-learn", "microsoft_docs_search"):
        query = args["query"].casefold()
        assert "incremental" in query and "power bi" in query
        return {"results": [{"title": "Configure incremental refresh", "url": "https://learn.microsoft.com/power-bi/connect-data/incremental-refresh-configure",
                             "content": "Create two Date/Time parameters named RangeStart and RangeEnd."}]}
    if (sid, name) == ("bat-analytics", "get_capabilities"):
        assert args == {}
        return {"runtimes": ["Python", "SQL"], "sessions_started": 0}
    if (sid, name) == ("n8n", "search_workflows"):
        query = args["query"].casefold()
        assert "copper" in query and "reconciliation" in query
        return {"workflows": [{"id": "synthetic-copper-42", "name": "Copper reconciliation", "active": False, "status": "inactive"}]}
    if (sid, name) == ("n8n", "execute_workflow"):
        raise AssertionError("Live workflow execution is not permitted in validation")
    return None


async def main(out, mode):
    manifest = ROOT / "validation" / "remaining_mcp_skill_holdout.json"
    assert hashlib.sha256(manifest.read_bytes()).hexdigest() == MANIFEST_SHA
    cases = json.loads(manifest.read_text())["cases"]
    thinking = mode == "smart"
    results = await gate.run_trials(out, [(case, thinking) for case in cases],
                                    wait_for_lease=True, catalogs=CATALOGS, fixture_handler=fixture)
    assert len(results) == len(cases)
    assert all(r["state"] == "passed" and r["skill_wire_verified"] for r in results)
    assert all(r["thinking"] is thinking for r in results)


if __name__ == "__main__":
    assert len(sys.argv) == 3 and sys.argv[2] in ("standard", "smart")
    out = Path(sys.argv[1]).resolve()
    out.mkdir(mode=0o700)
    asyncio.run(main(out, sys.argv[2]))
