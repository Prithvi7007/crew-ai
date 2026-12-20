"""Contract suite against the actual MCP SDK, not a simulated JSON-RPC server."""
import asyncio
import importlib.util
import json
from pathlib import Path
import socket
import subprocess
import sys
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

SDK_AVAILABLE = importlib.util.find_spec("mcp") is not None
FIXTURE = Path(__file__).parent / "fixtures" / "engine_v2_fastmcp.py"

@asynccontextmanager
async def stdio_connection():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    async with stdio_client(StdioServerParameters(command=sys.executable, args=[str(FIXTURE)])) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            yield session

@asynccontextmanager
async def http_connection(methods=None):
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    proc = subprocess.Popen([sys.executable, str(FIXTURE), "streamable-http", str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            if proc.poll() is not None:
                raise RuntimeError("MCP fixture exited before listening")
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.close()
                await writer.wait_closed()
                break
            except OSError:
                await asyncio.sleep(.05)
        else:
            raise RuntimeError("MCP fixture did not start")
        async def count_requests(request):
            if methods is not None and request.method == "POST":
                payload = json.loads(request.content)
                methods.append(payload.get("method"))
        async with httpx.AsyncClient(trust_env=False, timeout=30,
                                     event_hooks={"request": [count_requests]}) as client:
            async with streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=client) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

@unittest.skipUnless(SDK_AVAILABLE, "isolated MCP contract dependencies are not installed")
class McpContractTests(unittest.IsolatedAsyncioTestCase):
    def adapter(self, session):
        try:
            from engine_v2.mcp_session import McpSession
        except ImportError as exc:
            self.fail(f"Engine V2 MCP adapter missing: {exc}")
        return McpSession(session)

    async def assert_contract(self, connection):
        async with connection() as session:
            adapter = self.adapter(session)
            tools = {tool["name"]: tool for tool in await adapter.discover()}
            self.assertEqual(set(tools), {"scalar", "nullable", "strings", "nested", "fail", "large"})
            self.assertIn("anyOf", tools["nullable"]["inputSchema"]["properties"]["value"])
            self.assertEqual(tools["strings"]["inputSchema"]["properties"]["values"]["items"]["type"], "string")
            self.assertIn("$defs", tools["nested"]["inputSchema"])
            self.assertEqual(tools["nested"]["inputSchema"]["properties"]["query"]["$ref"], "#/$defs/Query")
            self.assertTrue(tools["scalar"]["annotations"]["readOnlyHint"])
            self.assertNotIn("annotations", tools["nullable"])
            self.assertEqual((await adapter.invoke("nullable", {"value": None}))["content"][0]["text"], "null")
            self.assertEqual((await adapter.invoke("strings", {"values": ["a", "b"]}))["structuredContent"], {"result": ["a", "b"]})
            self.assertEqual((await adapter.invoke("nested", {"query": {"name": "a", "count": 2}}))["structuredContent"], {"name": "a", "count": 2})
            error = await adapter.invoke("fail", {})
            self.assertTrue(error["isError"])
            self.assertIn("fixture error: invalid query", error["content"][0]["text"])
            self.assertEqual((await adapter.invoke("scalar", {"value": "still connected"}))["content"][0]["text"], "still connected")
            large = await adapter.invoke("large", {})
            self.assertEqual(len(large["content"][0]["text"]), 1_000_000)

    async def test_stdio_real_contract(self):
        await self.assert_contract(stdio_connection)

    async def test_http_real_contract(self):
        methods = []
        await self.assert_contract(lambda: http_connection(methods))
        self.assertEqual(methods.count("initialize"), 1)
        self.assertEqual(methods.count("tools/list"), 1)
        self.assertEqual(methods.count("tools/call"), 6)

    async def test_paginated_tools_and_repeated_cursor(self):
        from mcp.types import ListToolsResult, Tool
        session = AsyncMock()
        page = ListToolsResult(tools=[Tool(name="one", inputSchema={"type": "object"})], nextCursor="second")
        final = ListToolsResult(tools=[Tool(name="two", inputSchema={"type": "object"})])
        session.list_tools.side_effect = [page, final]
        self.assertEqual([item["name"] for item in await self.adapter(session).discover()], ["one", "two"])
        session.list_tools.side_effect = [page, ListToolsResult(tools=final.tools, nextCursor="second")]
        with self.assertRaisesRegex(ValueError, "cursor"):
            await self.adapter(session).discover()

    async def test_invocation_requires_discovery_and_safe_output_schema(self):
        from mcp.types import ListToolsResult, Tool
        session = AsyncMock()
        adapter = self.adapter(session)
        with self.assertRaisesRegex(ValueError, "discover"):
            await adapter.invoke("missing", {})
        session.call_tool.assert_not_awaited()
        session.send_request.assert_not_awaited()
        session.list_tools.return_value = ListToolsResult(tools=[
            Tool(name="unknown_output", inputSchema={"type": "object"},
                 outputSchema={"type": "object", "properties": {
                     "value": {"$ref": "https://example.invalid/remote"}}})])
        await adapter.discover()
        with self.assertRaisesRegex(ValueError, "external"):
            await adapter.invoke("unknown_output", {})
        session.call_tool.assert_not_awaited()
        session.send_request.assert_not_awaited()

    async def test_duplicate_tool_names_do_not_hide_valid_siblings(self):
        from mcp.types import ListToolsResult, Tool
        from engine_v2.catalog import normalize_catalog
        session = AsyncMock()
        tool = Tool(name="one", inputSchema={"type": "object"})
        other = Tool(name="two", inputSchema={"type": "object"})
        session.list_tools.return_value = ListToolsResult(tools=[tool, tool, other])
        adapter = self.adapter(session)
        catalog = normalize_catalog("test_server", await adapter.discover())
        self.assertEqual([r.name for r in catalog.tools], ["two"])
        self.assertTrue(all(d.name == "one" for d in catalog.diagnostics))
        with self.assertRaisesRegex(ValueError, "discover"):
            await adapter.invoke("one", {})
        session.call_tool.assert_not_awaited()
        session.send_request.assert_not_awaited()

    async def test_invalid_structured_result_is_preserved_as_validation_failure(self):
        from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool
        session = AsyncMock()
        session.list_tools.return_value = ListToolsResult(tools=[
            Tool(name="structured", inputSchema={"type": "object"},
                 outputSchema={"type": "object", "required": ["count"],
                               "properties": {"count": {"type": "integer"}}})])
        session.send_request.return_value = CallToolResult(
            content=[TextContent(type="text", text="original server result")],
            structuredContent={"count": "wrong"})
        adapter = self.adapter(session)
        await adapter.discover()
        result = await adapter.invoke("structured", {})
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"], {"count": "wrong"})
        self.assertEqual(result["content"][0]["text"], "original server result")
        self.assertIn("validationError", result)

    async def test_configured_secret_is_redacted_from_real_tool_result(self):
        from engine_v2.mcp_session import McpSession
        async with stdio_connection() as session:
            adapter = McpSession(session, sensitive_values=("fixture-secret-value",))
            await adapter.discover()
            result = await adapter.invoke("scalar", {"value": "before fixture-secret-value after"})
            self.assertNotIn("fixture-secret-value", json.dumps(result))
            self.assertIn("before [REDACTED] after", result["content"][0]["text"])

    async def test_discovered_tool_and_permission_contract(self):
        from engine_v2.catalog import normalize_catalog, canonical_digest
        from engine_v2.authorization import ReviewedGrant, ApprovalReceipt, authorize
        methods = []
        async with http_connection(methods) as session:
            adapter = self.adapter(session)
            catalog = normalize_catalog("fixture", await adapter.discover())
            tool = next(t for t in catalog.tools if t.name == "nullable")
            args = {"value": None}
            grant = ReviewedGrant("p", "fixture", tool.name, tool.schema_digest,
                                  "approval_required", "review1")
            decision = authorize(tool, grant, args, project_id="p", operation_id="op")
            self.assertEqual(decision.status, "approval_required")
            self.assertNotIn("tools/call", methods)
            approval = ApprovalReceipt("p", "fixture", tool.name, tool.schema_digest,
                                       "review1", canonical_digest(args), "op", "approved")
            decision = authorize(tool, grant, args, approval, project_id="p", operation_id="op")
            self.assertEqual(decision.status, "ready_for_atomic_claim")
            # Test-only fixture: actual atomic DB claiming is a later phase.
            result = await adapter.invoke(tool.name, args)
            self.assertEqual(result["content"][0]["text"], "null")
            self.assertEqual(methods.count("tools/call"), 1)

if __name__ == "__main__":
    unittest.main()
