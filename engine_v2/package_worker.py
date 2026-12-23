"""Opt-in, operator-provisioned stdio MCP workers.

The gateway never invokes npm/npx, a shell, a container runtime, or a command
from a connector configuration. Only a fixed profile socket may be reached.
The operator stages an immutable, reviewed package in a separate worker jail.
"""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import uuid

PACKAGE = "@cablate/mcp-google-map"
SECRET_NAME = "GOOGLE_MAPS_API_KEY"
MANIFEST_DIRECTORY = Path("/etc/crew-ai/package-workers")
SOCKET_DIRECTORY = Path("/run/crew-ai-package-workers")
VERSION = re.compile(r"(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})")
ENDPOINT = re.compile(r"package:" + re.escape(PACKAGE) + r"@(" + VERSION.pattern + r")#([0-9a-f]{64})")
HEX = re.compile(r"[0-9a-f]{64}")
PROFILES = frozenset({"primary", "secondary"})
CONFIG_LIMIT = 16384
REQUEST_LIMIT = 65536
RESPONSE_LIMIT = 262144
SESSION_RESPONSE_LIMIT = 4 * 1024 * 1024
SESSION_REQUEST_LIMIT = 1024 * 1024
TIMEOUT = 8
NOT_PROVISIONED = "Google Maps package worker is not provisioned for this account"


class PackageUnavailable(ValueError):
    """Sanitized user-facing package diagnostic; never includes config content."""


@dataclass(frozen=True)
class PackageConfig:
    endpoint: str
    token: str = field(repr=False)

    @property
    def version(self):
        return ENDPOINT.fullmatch(self.endpoint)[1]


@dataclass(frozen=True)
class _Manifest:
    profile: str
    version: str
    artifact_sha256: str
    socket_path: Path


def is_endpoint(value):
    return isinstance(value, str) and ENDPOINT.fullmatch(value) is not None


def validate_endpoint(value):
    if not is_endpoint(value):
        raise PackageUnavailable("Unsupported package endpoint")
    return value


def _strict_json(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError()
            result[key] = value
        return result

    def reject(_):
        raise ValueError()

    return json.loads(raw, object_pairs_hook=unique, parse_constant=reject)


def _valid_token(value):
    return (isinstance(value, str) and 1 <= len(value) <= 4096
            and all(33 <= ord(c) <= 126 for c in value)
            and value not in ("YOUR_API_KEY", "YOUR_GOOGLE_MAPS_API_KEY", "<your-google-maps-api-key>", "<GOOGLE_MAPS_API_KEY>"))


def _config_values(config):
    try:
        if isinstance(config, str):
            if len(config.encode()) > CONFIG_LIMIT:
                raise ValueError()
            config = _strict_json(config)
        elif len(json.dumps(config, allow_nan=False).encode()) > CONFIG_LIMIT:
            raise ValueError()
        if not isinstance(config, dict):
            raise ValueError()
        if set(config) == {"mcpServers"}:
            servers = config["mcpServers"]
            if not isinstance(servers, dict) or len(servers) != 1:
                raise ValueError()
            label, config = next(iter(servers.items()))
            if not isinstance(label, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", label):
                raise ValueError()
        if not isinstance(config, dict) or set(config) != {"command", "args", "env"}:
            raise ValueError()
        args, env = config["args"], config["env"]
        # Recognize a standard npm client configuration WITHOUT executing it.
        # No npm flags except -y, exact package name and explicit --stdio.
        if (config["command"] != "npx" or not isinstance(args, list)
                or len(args) not in (2, 3) or args[0] != "-y"
                or (len(args) == 3 and args[2] != "--stdio")
                or not isinstance(args[1], str)
                or not isinstance(env, dict) or set(env) != {SECRET_NAME}
                or not _valid_token(env[SECRET_NAME])):
            raise ValueError()
        if args[1] == PACKAGE:
            version = None
        elif args[1].startswith(PACKAGE + "@") and VERSION.fullmatch(args[1][len(PACKAGE) + 1:]):
            version = args[1][len(PACKAGE) + 1:]
        else:
            raise ValueError()
        return version, env[SECRET_NAME]
    except (ValueError, TypeError, RecursionError, UnicodeError, OverflowError):
        raise PackageUnavailable("Use one supported Google Maps stdio configuration with its API key") from None


def _profile():
    # The legacy single-account service is the primary profile. A malformed
    # profile must not silently select the primary worker.
    profile = os.environ.get("CREW_AI_PROFILE", "primary")
    if profile not in PROFILES:
        raise PackageUnavailable(NOT_PROVISIONED)
    return profile


def _trusted_directory(path):
    # Directory names, parents, and ownership are fixed. Do not follow a
    # symlink or accept an account-writable path to credentials or sockets.
    for part in (path, *path.parents):
        info = part.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError()


def _manifest(required_version=None):
    try:
        profile = _profile()
        if os.geteuid() == 0:
            raise ValueError()
        _trusted_directory(MANIFEST_DIRECTORY)
        path = MANIFEST_DIRECTORY / (profile + ".json")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError()
            raw = stream.read(CONFIG_LIMIT + 1)
        if len(raw) > CONFIG_LIMIT:
            raise ValueError()
        manifest = _strict_json(raw)
        if (not isinstance(manifest, dict)
                or set(manifest) != {"profile", "package", "version", "artifact_sha256", "app_uid"}
                or manifest["profile"] != profile or manifest["package"] != PACKAGE
                or type(manifest["app_uid"]) is not int or manifest["app_uid"] != os.geteuid()
                or not isinstance(manifest["version"], str) or not VERSION.fullmatch(manifest["version"])
                or not isinstance(manifest["artifact_sha256"], str) or not HEX.fullmatch(manifest["artifact_sha256"])):
            raise ValueError()
        if required_version is not None and manifest["version"] != required_version:
            raise PackageUnavailable("Requested package version is not approved for this account")
        # The root-created listening socket is accessible only to the
        # configured gateway group. Socket peers are also checked after connect.
        _trusted_directory(SOCKET_DIRECTORY)
        socket_path = SOCKET_DIRECTORY / (profile + ".sock")
        info = socket_path.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o007:
            raise ValueError()
        return _Manifest(profile, manifest["version"], manifest["artifact_sha256"], socket_path)
    except PackageUnavailable:
        raise
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise PackageUnavailable(NOT_PROVISIONED) from None


def _endpoint_manifest(endpoint):
    validate_endpoint(endpoint)
    match = ENDPOINT.fullmatch(endpoint)
    manifest = _manifest(match[1])
    if manifest.artifact_sha256 != match[2]:
        raise PackageUnavailable("Package worker pin changed; reconnect to review the new artifact")
    return manifest


def current_pin(endpoint):
    """Revalidate the trusted profile pin before a new grant or dispatch."""
    return _endpoint_manifest(endpoint).artifact_sha256


def parse_config(config):
    """Resolve a recognized configuration to a reviewed operator's exact pin."""
    version, token = _config_values(config)
    manifest = _manifest(version)
    return PackageConfig(f"package:{PACKAGE}@{manifest.version}#{manifest.artifact_sha256}", token)


def preview_config(config):
    """Preview is non-networking and never returns the supplied credential."""
    version, _ = _config_values(config)
    try:
        manifest = _manifest(version)
        return {"package": PACKAGE, "version": manifest.version, "transport": "stdio",
                "configured": True, "reason": None}
    except PackageUnavailable as exc:
        return {"package": PACKAGE, "version": version, "transport": "stdio",
                "configured": False, "reason": str(exc)}


def _redact(value, token):
    if isinstance(value, str):
        return value.replace(token, "[REDACTED]")
    if isinstance(value, list):
        return [_redact(item, token) for item in value]
    if isinstance(value, dict):
        return {_redact(key, token): _redact(item, token) for key, item in value.items()}
    return value


class _Connection:
    def __init__(self, reader, writer, manifest=None):
        self.reader, self.writer = reader, writer
        self.manifest = manifest

        # Session budget is cumulative including the control handshake.
        self.read_bytes = self.written_bytes = 0

    async def send(self, value):
        try:
            raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode() + b"\n"
            self.written_bytes += len(raw)
            if len(raw) > REQUEST_LIMIT or self.written_bytes > SESSION_REQUEST_LIMIT:
                raise ValueError()
            self.writer.write(raw)
            await asyncio.wait_for(self.writer.drain(), TIMEOUT)
        except (OSError, ValueError, TypeError, TimeoutError, UnicodeError, RecursionError, OverflowError):
            raise PackageUnavailable("Package worker transport failed") from None

    async def receive(self):
        try:
            # asyncio's StreamReader limit bounds even unterminated lines.
            raw = await self.reader.readuntil(b"\n")
            self.read_bytes += len(raw)
            if len(raw) > RESPONSE_LIMIT or self.read_bytes > SESSION_RESPONSE_LIMIT:
                raise ValueError()
            value = _strict_json(raw)
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (OSError, ValueError, TypeError, EOFError, asyncio.LimitOverrunError,
                UnicodeError, RecursionError, OverflowError):
            raise PackageUnavailable("Package worker transport failed") from None


@asynccontextmanager
async def _open_connection(endpoint, token):
    validate_endpoint(endpoint)
    if not _valid_token(token):
        raise PackageUnavailable("Supply the Google Maps API key")
    manifest = _endpoint_manifest(endpoint)
    writer = None
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(str(manifest.socket_path), limit=RESPONSE_LIMIT), TIMEOUT)
        # systemd creates a root-owned listener outside the package jail.
        peer = writer.get_extra_info("socket").getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _, uid, _ = struct.unpack("3i", peer)
        if uid != 0:
            raise PackageUnavailable(NOT_PROVISIONED)
        connection = _Connection(reader, writer, manifest)
        await connection.send({"protocol": 1, "profile": manifest.profile, "package": PACKAGE,
                               "version": manifest.version, "artifact_sha256": manifest.artifact_sha256,
                               "credentials": {SECRET_NAME: token}})
        if await asyncio.wait_for(connection.receive(), TIMEOUT) != {"ready": True}:
            raise PackageUnavailable("Package worker could not start its reviewed package")
        yield connection
    except PackageUnavailable:
        raise
    except (OSError, ValueError, TypeError, TimeoutError, AttributeError):
        raise PackageUnavailable("Package worker unavailable") from None
    finally:
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), 1)
            except (OSError, TimeoutError):
                pass


class _WireSession:
    """Legacy transport interface; only bounded, expected JSON-RPC replies."""
    def __init__(self, connection, token):
        self.connection, self.token = connection, token

    async def exchange(self, method, params, notification=False):
        if (method not in {"initialize", "notifications/initialized", "tools/list", "tools/call"}
                or notification != (method == "notifications/initialized")):
            raise PackageUnavailable("Unsupported package worker MCP method")
        request = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            request["id"] = uuid.uuid4().hex
        if method == "tools/call" and self.connection.manifest is not None:
            if _manifest(self.connection.manifest.version) != self.connection.manifest:
                raise PackageUnavailable("Package worker pin changed")
        await self.connection.send(request)
        if notification:
            return None
        try:
            async with asyncio.timeout(TIMEOUT):
                for _ in range(32):
                    reply = await self.connection.receive()
                    if (reply.get("jsonrpc") != "2.0" or "method" in reply and "id" in reply):
                        raise ValueError()
                    if "id" not in reply and isinstance(reply.get("method"), str):
                        continue  # Notifications do not authorize server requests.
                    if (set(reply) != {"jsonrpc", "id", "result"} or reply["id"] != request["id"]
                            or not isinstance(reply["result"], dict)
                            or reply["result"].get("resultType") == "input_required"
                            or "task" in reply["result"]):
                        raise ValueError()
                    result = reply["result"]
                    return _redact(result, self.token) if method == "tools/call" else result
        except (ValueError, TimeoutError, RecursionError):
            pass
        raise PackageUnavailable("Package worker MCP response failed")

    async def initialize(self):
        versions = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
        result = await self.exchange("initialize", {"protocolVersion": versions[0], "capabilities": {},
                                                   "clientInfo": {"name": "CREW AI", "version": "package-worker-1"}})
        if result.get("protocolVersion") not in versions or not isinstance(result.get("capabilities"), dict):
            raise PackageUnavailable("Unsupported package worker MCP protocol")
        await self.exchange("notifications/initialized", {}, True)

    async def close(self):
        # The owning socket context closes the worker and its process.
        pass


@asynccontextmanager
async def open_wire_session(endpoint, token):
    async with _open_connection(endpoint, token) as connection:
        session = _WireSession(connection, token)
        await session.initialize()
        yield session


@asynccontextmanager
async def open_sdk_session(endpoint, token):
    """Official SDK session and initialization identity over bounded stdio."""
    import anyio
    from mcp import ClientSession, types
    from mcp.shared.message import SessionMessage

    async with _open_connection(endpoint, token) as connection:
        read_sender, read_stream = anyio.create_memory_object_stream(0)
        write_stream, write_receiver = anyio.create_memory_object_stream(0)

        async def receive():
            async with read_sender:
                while True:
                    try:
                        raw = await connection.receive()
                        # No server-driven requests (sampling, elicitation, etc.).
                        if "id" in raw and "method" in raw:
                            raise ValueError()
                        message = types.JSONRPCMessage.model_validate(raw)
                    except Exception:
                        # SDK exceptions can include remote payloads and tokens.
                        raise PackageUnavailable("Package worker MCP response failed") from None
                    await read_sender.send(SessionMessage(message))

        async def send():
            async with write_receiver:
                async for message in write_receiver:
                    body = message.message.model_dump(mode="json", by_alias=True, exclude_none=True)
                    if body.get("method") == "tools/call":
                        if _manifest(connection.manifest.version) != connection.manifest:
                            raise PackageUnavailable("Package worker pin changed")
                    await connection.send(body)

        async with anyio.create_task_group() as group:
            group.start_soon(receive)
            group.start_soon(send)
            try:
                async with read_stream, write_stream, ClientSession(
                        read_stream, write_stream, read_timeout_seconds=timedelta(seconds=TIMEOUT)) as session:
                    initialized = await session.initialize()
                    yield session, initialized.serverInfo
            finally:
                group.cancel_scope.cancel()
