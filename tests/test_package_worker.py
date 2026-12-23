"""Package config, transport bounds and denial tests (no real package/network)."""
import asyncio
from contextlib import asynccontextmanager
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, AsyncMock
from types import SimpleNamespace
import struct

from engine_v2 import package_worker as p

TOKEN = "secret-google-maps-api-key"
SHA = "a" * 64
VERSION = "0.0.69"
ENDPOINT = f"package:{p.PACKAGE}@{VERSION}#{SHA}"
MANIFEST = p._Manifest("primary", VERSION, SHA, Path("/run/crew-ai-package-workers/primary.sock"))


def config(package=p.PACKAGE):
    return {"mcpServers": {"google-maps": {"command": "npx",
                                           "args": ["-y", package, "--stdio"],
                                           "env": {p.SECRET_NAME: TOKEN}}}}


class ConfigTests(unittest.TestCase):
    def test_redacted_config_and_exact_pin(self):
        with patch.object(p, "_manifest", return_value=MANIFEST) as manifest:
            parsed = p.parse_config(json.dumps(config()))
            self.assertEqual(parsed.endpoint, ENDPOINT)
            self.assertEqual(parsed.token, TOKEN)
            self.assertEqual(parsed.version, VERSION)
            manifest.assert_called_with(None)
            self.assertNotIn(TOKEN, repr(parsed))
            result = p.preview_config(config(p.PACKAGE + "@" + VERSION))
            self.assertTrue(result["configured"])
            self.assertEqual(result["version"], VERSION)
            manifest.assert_called_with(VERSION)
            self.assertNotIn(TOKEN, repr(result))

    def test_allowlist_denies_other_commands_args_env_and_tags(self):
        for changed in [
            {"command": "bash", "args": ["-c", "id"], "env": {p.SECRET_NAME: TOKEN}},
            {"command": "npx", "args": ["-y", "evil"], "env": {p.SECRET_NAME: TOKEN}},
            {"command": "npx", "args": ["-y", p.PACKAGE + "@latest"], "env": {p.SECRET_NAME: TOKEN}},
            {"command": "npx", "args": ["-y", p.PACKAGE, "--port", "80"], "env": {p.SECRET_NAME: TOKEN}},
            {"command": "npx", "args": ["-y", p.PACKAGE], "env": {p.SECRET_NAME: TOKEN, "NODE_OPTIONS": "--require evil.js"}},
            {"command": "npx", "args": ["-y", p.PACKAGE], "env": {p.SECRET_NAME: "YOUR_API_KEY"}},
            {"command": "npx", "args": ["-y", p.PACKAGE], "env": {p.SECRET_NAME: TOKEN}, "cwd": "/"},
            {"mcpServers": {"one": {}, "two": {}}},
            '{"command":"npx","command":"bash","args":[],"env":{}}',
        ]:
            with self.subTest():
                with patch.object(p, "_manifest") as manifest:
                    with self.assertRaises(p.PackageUnavailable) as error:
                        p.parse_config(changed)
                    manifest.assert_not_called()
                    self.assertNotIn(TOKEN, str(error.exception))

    def test_not_provisioned_and_changed_artifact_fail_closed(self):
        with patch.object(p, "_manifest", side_effect=p.PackageUnavailable(p.NOT_PROVISIONED)):
            self.assertFalse(p.preview_config(config())["configured"])
            with self.assertRaises(p.PackageUnavailable):
                p.parse_config(config())
        with patch.object(p, "_manifest", return_value=p._Manifest("primary", VERSION, "b" * 64, MANIFEST.socket_path)):
            with self.assertRaises(p.PackageUnavailable):
                p.current_pin(ENDPOINT)

    def test_manifest_profile_and_account_fail_closed(self):
        self.assertTrue(p.is_endpoint(ENDPOINT))
        for bad in (f"package:{p.PACKAGE}@{VERSION}", ENDPOINT + ";id",
                    "https://127.0.0.1/anything", "package:npm@latest"):
            self.assertFalse(p.is_endpoint(bad))
        with patch.dict(os.environ, {"CREW_AI_PROFILE": "../other"}):
            with self.assertRaises(p.PackageUnavailable):
                p._profile()
        with patch.object(p.os, "geteuid", return_value=0):
            with self.assertRaises(p.PackageUnavailable):
                p._manifest()


class Writer:
    def __init__(self):
        self.output = []
    def write(self, raw):
        self.output.append(raw)
    async def drain(self):
        pass


class WireTests(unittest.IsolatedAsyncioTestCase):
    async def test_line_bounds_duplicate_keys_and_budget(self):
        for bad in (b"x" * (p.RESPONSE_LIMIT + 2),
                    b'{"result":{},"result":{}}\n'):
            reader = asyncio.StreamReader(limit=p.RESPONSE_LIMIT)
            reader.feed_data(bad)
            connection = p._Connection(reader, Writer())
            with self.assertRaises(p.PackageUnavailable):
                await connection.receive()
        reader = asyncio.StreamReader(limit=p.RESPONSE_LIMIT)
        reader.feed_data(b'{"x":"ok"}\n')
        connection = p._Connection(reader, Writer())
        connection.read_bytes = p.SESSION_RESPONSE_LIMIT
        with self.assertRaises(p.PackageUnavailable):
            await connection.receive()
        with self.assertRaises(p.PackageUnavailable):
            await connection.send({"x": "a" * p.REQUEST_LIMIT})
        self.assertEqual(connection.writer.output, [])

    async def test_untrusted_socket_peer_never_receives_secret(self):
        if os.geteuid() == 0:
            self.skipTest("requires an unprivileged local peer")
        received = []
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fake.sock"

            async def server(reader, writer):
                received.append(await reader.read(65536))
                writer.close()
                await writer.wait_closed()

            try:
                listener = await asyncio.start_unix_server(server, path)
            except PermissionError:
                self.skipTest("execution sandbox disallows Unix listeners")
            try:
                with patch.object(p, "_manifest", return_value=p._Manifest("primary", VERSION, SHA, path)):
                    with self.assertRaises(p.PackageUnavailable):
                        async with p._open_connection(ENDPOINT, TOKEN):
                            self.fail("wrong peer must fail")
                for _ in range(10):
                    if received:
                        break
                    await asyncio.sleep(.01)
                self.assertEqual(received, [b""])
            finally:
                listener.close()
                await listener.wait_closed()

    async def test_mock_untrusted_peer_rejected_before_handshake(self):
        writer = Writer()
        writer.close = lambda: None
        writer.wait_closed = AsyncMock()
        writer.get_extra_info = lambda _: SimpleNamespace(
            getsockopt=lambda *a: struct.pack("3i", 123, 12345, 12345))
        with patch.object(p, "_manifest", return_value=MANIFEST), \
             patch.object(p.asyncio, "open_unix_connection", new=AsyncMock(return_value=(asyncio.StreamReader(), writer))):
            with self.assertRaises(p.PackageUnavailable):
                async with p._open_connection(ENDPOINT, TOKEN):
                    self.fail("untrusted peer must be denied")
        self.assertEqual(writer.output, [])
        writer.wait_closed.assert_awaited_once()

    async def test_legacy_session_redacts_calls_and_revalidates_pin(self):
        fake = FakeConnection()
        with patch.object(p, "_manifest", return_value=MANIFEST):
            session = p._WireSession(fake, TOKEN)
            await session.initialize()
            discovery = await session.exchange("tools/list", {})
            self.assertEqual(discovery["tools"][0]["name"], "lookup")
            receipt = await session.exchange("tools/call", {"name": "lookup", "arguments": {}})
            self.assertEqual(receipt["content"][0]["text"], "[REDACTED]")
        with patch.object(p, "_manifest", return_value=p._Manifest("primary", VERSION, "b" * 64, MANIFEST.socket_path)):
            with self.assertRaises(p.PackageUnavailable):
                await session.exchange("tools/call", {"name": "lookup", "arguments": {}})
        self.assertEqual(fake.calls.count("tools/call"), 1)

    async def test_server_request_and_interactive_result_denied(self):
        for result in ({"jsonrpc": "2.0", "id": 7, "method": "sampling/createMessage"},
                       {"jsonrpc": "2.0", "id": "unexpected", "result": {"resultType": "input_required"}}):
            fake = FakeConnection()
            async def receive():
                return result
            fake.receive = receive
            session = p._WireSession(fake, TOKEN)
            with self.assertRaises(p.PackageUnavailable):
                await session.exchange("tools/list", {})

    @unittest.skipUnless(importlib.util.find_spec("mcp") is not None,
                         "SDK not installed in the V1 environment")
    async def test_official_sdk_discovery_invoke_and_close(self):
        from engine_v2.mcp_session import McpSession
        fake = FakeConnection()

        @asynccontextmanager
        async def open_connection(endpoint, token):
            self.assertEqual(endpoint, ENDPOINT)
            self.assertEqual(token, TOKEN)
            try:
                yield fake
            finally:
                fake.closed = True

        with patch.object(p, "_open_connection", side_effect=open_connection), \
             patch.object(p, "_manifest", return_value=MANIFEST):
            async with p.open_sdk_session(ENDPOINT, TOKEN) as (raw, server_info):
                session = McpSession(raw, sensitive_values=(TOKEN,), server_info=server_info)
                self.assertEqual(session.server_names, ("test-package",))
                self.assertEqual([t["name"] for t in await session.discover()], ["lookup"])
                receipt = await session.invoke("lookup", {})
                self.assertFalse(receipt["isError"])
                self.assertEqual(receipt["content"][0]["text"], "[REDACTED]")
        self.assertTrue(fake.closed)
        self.assertEqual(fake.calls.count("tools/call"), 1)


class FakeConnection:
    def __init__(self):
        self.manifest = MANIFEST
        self.messages = asyncio.Queue()
        self.calls = []
        self.closed = False

    async def send(self, message):
        method = message.get("method")
        self.calls.append(method)
        if method == "initialize":
            result = {"protocolVersion": message["params"]["protocolVersion"],
                      "capabilities": {"tools": {}},
                      "serverInfo": {"name": "test-package", "version": VERSION}}
        elif method == "notifications/initialized":
            return
        elif method == "tools/list":
            result = {"tools": [{"name": "lookup", "description": "Review lookup",
                                  "inputSchema": {"type": "object", "properties": {}}}]}
        elif method == "tools/call":
            result = {"content": [{"type": "text", "text": TOKEN}], "isError": False}
        else:
            raise AssertionError(method)
        await self.messages.put({"jsonrpc": "2.0", "id": message["id"], "result": result})

    async def receive(self):
        return await self.messages.get()


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_forward_bounded_without_subprocess(self):
        path = Path(__file__).resolve().parents[1] / "deploy/package-worker/worker.py"
        spec = importlib.util.spec_from_file_location("package_worker_service", path)
        worker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(worker)
        line = b'{"request":1}\n'
        reader = asyncio.StreamReader()
        reader.feed_data(line)
        reader.feed_eof()
        writer = Writer()
        await worker._forward(reader, writer, 1024, 1024)
        self.assertEqual(writer.output, [line])
        reader = asyncio.StreamReader()
        reader.feed_data(line * 2)
        reader.feed_eof()
        writer = Writer()
        with self.assertRaises(ValueError):
            await worker._forward(reader, writer, len(line), len(line))
        self.assertEqual(writer.output, [line])


if __name__ == "__main__":
    unittest.main()
