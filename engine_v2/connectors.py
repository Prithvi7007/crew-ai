"""SDK transport for existing service-owned direct MCP connections.

No legacy grants, raw credentials, endpoints, or headers are exposed to the
model. The caller must enforce project review and commit its durable claim
before invoking. Managed/stateless relay routes are deliberately not migrated.
"""
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import timedelta
import logging
import os

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .catalog import canonical_digest, normalize_catalog
from .mcp_session import McpSession
from .registry import ConnectorCatalog, RegistryDiagnostic

LOCAL = "http://127.0.0.1:8777/mcp"
from mcp_connections import MAX_DIRECT_CONNECTORS as MAX_CONNECTORS
MAX_TOOLS = 256
MAX_PAGES = 8
MAX_CATALOG_SECONDS = 35
DISCOVERY_REQUEST_SECONDS = 8
DEFAULT_TOOL_SECONDS = 120
MAX_TOOL_SECONDS = 300
PUBLIC_REQUEST_LIMIT = 65536
PUBLIC_RESPONSE_LIMIT = 262144


class ConnectorUnavailable(ValueError):
    """A sanitized diagnostic, independent of server-controlled error text."""


def _tool_timeout_seconds():
    """Operator-controlled bounded deadline, never part of a tool's arguments."""
    try:
        seconds = int(os.environ.get("CREW_MCP_TOOL_TIMEOUT_SECONDS", DEFAULT_TOOL_SECONDS))
        if 1 <= seconds <= MAX_TOOL_SECONDS:
            return seconds
    except (ValueError, TypeError):
        pass
    return DEFAULT_TOOL_SECONDS


@dataclass(frozen=True)
class _Binding:
    server_id: str
    endpoint: str
    epoch: str
    token: str = field(repr=False)

    @property
    def revision(self):
        # The service's epoch is randomized on connect. Including the actual
        # credential in this one-way binding also invalidates grants when a
        # trusted operator rotates it without rotating the connection epoch.
        return canonical_digest([self.server_id, self.endpoint, self.epoch, self.token])


def _configured():
    """Reuse the trusted V1 storage/validation, but never its granted descriptors."""
    import mcp_direct
    import mcp_registry

    legacy, managed = mcp_registry.catalogs()
    reserved = set(legacy) | set(managed)
    records = [r for r in mcp_direct.records() if r["endpoint"] != LOCAL]
    diagnostics = [RegistryDiagnostic(sid, "", "managed or legacy relay unsupported by SDK adapter")
                   for sid in sorted(reserved)]
    counts = Counter(record["id"] for record in records)
    if len(records) > MAX_CONNECTORS:
        raise ConnectorUnavailable("configured direct connector limit exceeded")
    bindings = {}
    for record in records:
        sid = record["id"]
        if sid in reserved or counts[sid] != 1:
            diagnostics.append(RegistryDiagnostic(sid, "", "ambiguous configured connector identity"))
            continue
        bindings[sid] = _Binding(sid, record["endpoint"], record["epoch"], record["token"])
    return bindings, diagnostics


# The pinned SDK logs whole malformed JSON/SSE messages, and session IDs, even
# on some non-debug paths. Suppress those raw logs inside the private SDK tasks
# (not elsewhere in the process). Public diagnostics are intentionally generic.
_private_sdk = ContextVar("engine_v2_private_sdk", default=False)


class _PrivateLogFilter(logging.Filter):
    def filter(self, record):
        return not _private_sdk.get()


_log_filter = _PrivateLogFilter()


def _protect_sdk_logs():
    names = ("", "client", "mcp.client.streamable_http", "httpx", "httpcore",
             "httpcore.connection", "httpcore.http11", "httpcore.http2",
             "httpcore.connection_pool", "httpcore.proxy")
    for name in names:
        logger = logging.getLogger(name)
        if _log_filter not in logger.filters:
            logger.addFilter(_log_filter)


class _BoundedStream(httpx.AsyncByteStream):
    def __init__(self, stream, limit):
        self.stream, self.limit = stream, limit

    async def __aiter__(self):
        remaining = self.limit
        async for chunk in self.stream:
            remaining -= len(chunk)
            if remaining < 0:
                raise ConnectorUnavailable("MCP response exceeds configured limit")
            yield chunk

    async def aclose(self):
        await self.stream.aclose()


class _PinnedTransport(httpx.AsyncBaseTransport):
    """Only this exact pinned URL may ever reach the underlying HTTP transport."""
    def __init__(self, url, hostname, token, *, inner=None):
        self._url = httpx.URL(url)
        self._private = self._url.scheme == "http" and hostname is None
        if self._private:
            if not self._private_allowed(url, token):
                raise ConnectorUnavailable("Private MCP endpoint is not operator approved")
        elif self._url.scheme != "https" or hostname is None:
            raise ConnectorUnavailable("Unsupported MCP HTTP transport")
        self._hostname = hostname
        self._token = token
        self._request_limit = PUBLIC_REQUEST_LIMIT
        self._response_limit = PUBLIC_RESPONSE_LIMIT
        self._inner = inner if inner is not None else httpx.AsyncHTTPTransport(
            verify=True, trust_env=False, retries=0,
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=2),
        )

    @staticmethod
    def _private_allowed(url, token):
        import mcp_direct
        try:
            return mcp_direct.private_endpoint(str(url)) and mcp_direct.valid_credential(str(url), token)
        except ValueError:
            return False

    async def handle_async_request(self, request):
        if self._private and not self._private_allowed(self._url, self._token):
            raise ConnectorUnavailable("Private MCP policy changed or revoked")
        if request.url != self._url or request.method not in ("GET", "POST", "DELETE"):
            raise ConnectorUnavailable("unexpected MCP transport destination")
        # Server-controlled cookies/redirects and ambient auth never propagate.
        request.headers.pop("cookie", None)
        request.headers.pop("authorization", None)
        request.headers.pop("proxy-authorization", None)
        request.headers["Host"] = self._hostname or self._url.netloc.decode("ascii")
        request.headers["Accept-Encoding"] = "identity"
        if self._token:
            request.headers["Authorization"] = "Bearer " + self._token
        if self._hostname:
            request.extensions["sni_hostname"] = self._hostname
        else:
            request.extensions.pop("sni_hostname", None)
        if len(await request.aread()) > self._request_limit:
            raise ConnectorUnavailable("MCP request exceeds configured limit")
        response = await self._inner.handle_async_request(request)
        if (300 <= response.status_code < 400
                or response.headers.get("content-encoding", "identity").lower() != "identity"):
            await response.aclose()
            raise ConnectorUnavailable("unsupported MCP HTTP response")
        response.headers.pop("set-cookie", None)
        response.stream = _BoundedStream(response.stream, self._response_limit)
        return response

    async def aclose(self):
        await self._inner.aclose()


class _BoundedSession:
    """Cap SDK list pagination before its caller can accumulate unbounded tools."""
    def __init__(self, session):
        self._session = session
        self._pages = self._tools = 0

    async def list_tools(self, *, cursor=None):
        if cursor is None:
            self._pages = self._tools = 0
        elif not isinstance(cursor, str) or not 0 < len(cursor) <= 512:
            raise ConnectorUnavailable("invalid MCP discovery cursor")
        self._pages += 1
        if self._pages > MAX_PAGES:
            raise ConnectorUnavailable("MCP catalog exceeds configured limit")
        page = await self._session.list_tools(cursor=cursor)
        self._tools += len(page.tools)
        if self._tools > MAX_TOOLS:
            raise ConnectorUnavailable("MCP catalog exceeds configured limit")
        return page

    async def send_request(self, *args, **kwargs):
        result = await self._session.send_request(*args, **kwargs)
        if (getattr(result, "resultType", None) == "input_required"
                or getattr(result, "task", None) is not None):
            raise ConnectorUnavailable("unsupported MCP interactive or task result")
        return result


@asynccontextmanager
async def _open_session(binding):
    # Public targets retain pinned public IPv4/TLS. Private targets require an
    # exact operator allowlist, strong bearer and loopback-only tunnel.
    import mcp_direct

    if binding.endpoint == LOCAL:
        raise ConnectorUnavailable("Development Bridge is not a product connector")
    tool_timeout = _tool_timeout_seconds()
    if binding.endpoint.startswith("package:"):
        from .package_worker import open_sdk_session
        async with open_sdk_session(binding.endpoint,binding.token) as (session, server_info):
            if "development bridge" in server_info.name.lower():
                raise ConnectorUnavailable("Development Bridge is not a product connector")
            yield McpSession(_BoundedSession(session),sensitive_values=(binding.token,),
                             invoke_timeout_seconds=tool_timeout, server_info=server_info)
        return
    url, hostname = await mcp_direct.target(binding.endpoint)
    transport = _PinnedTransport(url, hostname, binding.token)
    # A hosted tool may need much longer than discovery to return its first
    # response. Set the HTTP read-inactivity limit to accommodate that work;
    # connection, writes, initialization and catalog requests stay short.
    timeout = httpx.Timeout(DISCOVERY_REQUEST_SECONDS,
                            read=max(DISCOVERY_REQUEST_SECONDS, tool_timeout))
    async with httpx.AsyncClient(transport=transport, timeout=timeout,
                                 trust_env=False, follow_redirects=False) as client:
        async with streamable_http_client(url, http_client=client) as (read, write, _):
            async with ClientSession(read, write,
                                     read_timeout_seconds=timedelta(seconds=DISCOVERY_REQUEST_SECONDS)) as session:
                initialized=await session.initialize()
                if "development bridge" in initialized.serverInfo.name.lower():
                    raise ConnectorUnavailable("Development Bridge is not a product connector")
                yield McpSession(_BoundedSession(session), sensitive_values=(binding.token,),
                                 invoke_timeout_seconds=tool_timeout, server_info=initialized.serverInfo)


def _secret_bearing(value, token):
    if not token:
        return False
    if isinstance(value, str):
        return token in value
    if isinstance(value, list):
        return any(_secret_bearing(item, token) for item in value)
    if isinstance(value, dict):
        return any(_secret_bearing(k, token) or _secret_bearing(v, token) for k, v in value.items())
    return False


async def _discover(binding, session):
    tools = await asyncio.wait_for(session.discover(), MAX_CATALOG_SECONDS)
    if len(tools) > MAX_TOOLS:
        raise ConnectorUnavailable("MCP catalog exceeds configured limit")
    # Reject any tool which echoes its connector's own credential in any schema,
    # name, description or annotation. No raw names/values in its diagnostic.
    safe, diagnostics = [], []
    counts = Counter(t.get("name") for t in tools)
    for tool in tools:
        if isinstance(tool.get("name"),str) and tool["name"].startswith(("crew_", "rea_", "wedding_")):
            # Development Bridge is for development outside the CREW AI app.
            continue
        if _secret_bearing(tool, binding.token):
            diagnostics.append(RegistryDiagnostic(binding.server_id, "", "tool metadata contains connector credential"))
        elif counts[tool.get("name")] > 1:
            # Do not let rejecting a secret-bearing duplicate make the other
            # duplicate appear unique.
            diagnostics.append(RegistryDiagnostic(binding.server_id, tool.get("name", ""), "duplicate tool identity"))
        else:
            safe.append(tool)
    catalog = normalize_catalog(binding.server_id, safe)
    # Keep exact wire definitions privately, including output schema, to
    # reject changes before a call; catalog normalization is not the authority
    # for the outer dispatch grant.
    accepted = {t.name for t in catalog.tools}
    wire = {t["name"]: canonical_digest(t) for t in safe if t["name"] in accepted}
    return ConnectorCatalog(binding.server_id, binding.revision, catalog, wire), wire, diagnostics


@dataclass
class _Live:
    binding: _Binding
    session: McpSession
    snapshot: ConnectorCatalog
    wire: dict
    diagnostics: list
    current_wire: dict = field(init=False)
    active: bool = True

    def __post_init__(self):
        self.current_wire = self.wire


async def _own_session(binding, ready, release):
    """Each SDK task group belongs to its own task; failures remain isolated."""
    marker = _private_sdk.set(True)
    live = None
    try:
        async with _open_session(binding) as session:
            snapshot, wire, diagnostics = await _discover(binding, session)
            live = _Live(binding, session, snapshot, wire, diagnostics)
            ready.set_result(live)
            await release.wait()
    except Exception:
        # Protocol and child task errors may contain secrets or arbitrary text.
        if not ready.done():
            ready.set_result(None)
    finally:
        if live is not None:
            live.active = False
        _private_sdk.reset(marker)
        if not ready.done():
            ready.set_result(None)


class ConnectorManager:
    """Turn-owned initialized sessions; no network destination in invoke inputs."""
    def __init__(self, live, diagnostics):
        self._live = live
        self.diagnostics = diagnostics
        self._closed = False

    @property
    def snapshots(self):
        # Do not keep offering a session invalidated by a transport failure.
        # Already-received durable results remain separate from this catalog.
        if self._closed:
            return []
        return [deepcopy(item.snapshot) for item in self._live.values() if item.active]

    @property
    def skill_connector_keys(self):
        from native_mcp_skills import connector_key
        if self._closed:
            return {}
        return {sid: connector_key(item.binding.endpoint) for sid, item in self._live.items() if item.active}

    @property
    def connector_names(self):
        # Prefer the service's initialized MCP identity; retain configured
        # host/package labels as aliases. Neither is authorization. Keep a
        # multimap so equal advertised names cannot overwrite a connection.
        from urllib.parse import urlsplit
        import re
        names = {}
        if self._closed:
            return names
        tokens = tuple(item.binding.token for item in self._live.values() if item.binding.token)
        for sid, item in self._live.items():
            if not item.active:
                continue
            endpoint = item.binding.endpoint
            if endpoint.startswith("package:"):
                # Drop the immutable version and integrity pin from the label.
                label = endpoint.split(":", 1)[1].split("#", 1)[0].rsplit("@", 1)[0]
            else:
                host_labels = (urlsplit(endpoint).hostname or "").split(".")
                label = next((part for part in host_labels[:-1] if part not in ("www", "mcp", "api")), "")
            for alias in (*getattr(item.session, "server_names", ()), label):
                # Only short display labels, never URLs, paths, controls or
                # known credentials. Server metadata is untrusted text.
                if (not isinstance(alias, str) or not alias.strip() or len(alias) > 256
                        or not alias.isprintable() or any(token in alias for token in tokens)
                        or not re.fullmatch(r"(?:[\w][\w ._()+-]*|@[\w.-]+/[\w.-]+)", alias)
                        or alias.casefold() in ("www", "mcp", "api")):
                    continue
                ids = names.setdefault(alias.strip(), [])
                if sid not in ids:
                    ids.append(sid)
        return names

    def _verified(self, server_id, tool_name):
        item = self._live.get(server_id)
        if self._closed or item is None or not item.active or tool_name not in item.wire:
            raise ConnectorUnavailable("MCP tool is not in an active verified catalog")
        try:
            bindings, _ = _configured()
        except Exception:
            raise ConnectorUnavailable("configured MCP connectors unavailable") from None
        if bindings.get(server_id) != item.binding:
            raise ConnectorUnavailable("MCP connection changed or disconnected")
        return item

    def validate_arguments(self, server_id, tool_name, arguments):
        self._verified(server_id,tool_name)
        try:
            bindings,_=_configured()
            if any(_secret_bearing(arguments,b.token) for b in bindings.values()):
                raise ConnectorUnavailable("Connector credentials may not be tool arguments")
        except ConnectorUnavailable:raise
        except Exception:raise ConnectorUnavailable("MCP arguments unavailable") from None

    async def prepare_invoke(self, server_id, tool_name):
        """Refresh exact wire contract BEFORE the caller's final grant/claim check."""
        item = self._verified(server_id, tool_name)
        marker = _private_sdk.set(True)
        try:
            _, wire, _ = await _discover(item.binding, item.session)
            item.current_wire = wire
            if wire.get(tool_name) != item.wire[tool_name]:
                item.active = False
                raise ConnectorUnavailable("MCP tool contract changed since discovery")
            self._verified(server_id, tool_name)
        except Exception:
            item.active = False
            raise ConnectorUnavailable("MCP tool contract or connection changed") from None
        finally:
            _private_sdk.reset(marker)

    async def fetch_reviewed_export(self, admission):
        # Internal-only transport; the runtime owns scope/grant checks and the
        # separate durable read claim. No model-callable URL parameter.
        from .provider_exports import fetch_bytes
        status=admission.policy['status']
        item=self._verified(status['server_id'],status['tool_name'])
        if item.current_wire.get(status['tool_name'])!=item.wire[status['tool_name']]:
            raise ConnectorUnavailable("Export status contract changed")
        if _secret_bearing(admission.path,item.binding.token):
            raise ConnectorUnavailable("Invalid export locator")
        marker=_private_sdk.set(True)
        try:return await fetch_bytes(admission,item.binding.endpoint,item.binding.token)
        finally:_private_sdk.reset(marker)

    async def fetch_reviewed_asset(self, admission):
        from .provider_assets import bindings,fetch_bytes
        verified=[]
        for binding in bindings(admission.policy):
            item=self._verified(binding['server_id'],binding['tool_name'])
            if item.current_wire.get(binding['tool_name'])!=item.wire[binding['tool_name']]:
                raise ConnectorUnavailable("Asset tool contract changed")
            verified.append(item)
        item=verified[-1]
        if _secret_bearing(admission.path,item.binding.token):
            raise ConnectorUnavailable("Invalid asset locator")
        marker=_private_sdk.set(True)
        try:return await fetch_bytes(admission,item.binding.endpoint,item.binding.token)
        finally:_private_sdk.reset(marker)

    async def invoke(self, server_id, tool_name, arguments):
        """Dispatch once; caller must already recheck and claim its exact grant."""
        self.validate_arguments(server_id,tool_name,arguments)
        item = self._verified(server_id, tool_name)
        if item.current_wire.get(tool_name) != item.wire[tool_name]:
            raise ConnectorUnavailable("MCP tool contract changed since discovery")
        marker = _private_sdk.set(True)
        try:
            async with asyncio.timeout(_tool_timeout_seconds()):
                return await item.session.invoke(tool_name, arguments)
        except Exception:
            # Dispatch might have occurred: do not retry or reinterpret as safe.
            item.active = False
            raise ConnectorUnavailable("MCP invocation failed; outcome may be unknown") from None
        finally:
            _private_sdk.reset(marker)


@asynccontextmanager
async def open_catalogs(server_ids=None):
    """Discover configured direct connections without invoking or granting tools."""
    _protect_sdk_logs()
    try:
        bindings, diagnostics = _configured()
    except Exception:
        bindings, diagnostics = {}, [RegistryDiagnostic("", "", "configured MCP connectors unavailable")]
    if server_ids is not None:
        bindings={sid:binding for sid,binding in bindings.items() if sid in server_ids}
        diagnostics=[item for item in diagnostics if not item.server_id or item.server_id in server_ids]
    release = asyncio.Event()
    futures, tasks = {}, []
    loop = asyncio.get_running_loop()
    manager = None
    try:
        for sid, binding in bindings.items():
            ready = futures[sid] = loop.create_future()
            tasks.append(asyncio.create_task(_own_session(binding, ready, release)))
        # Bounded even if SDK initialization or malicious streaming never returns.
        if futures:
            await asyncio.wait(futures.values(), timeout=MAX_CATALOG_SECONDS + 6)
        live = {}
        try:
            current, _ = _configured()
        except Exception:
            current = {}
        for sid, future in futures.items():
            item = future.result() if future.done() and not future.cancelled() else None
            if item is None or not item.active or current.get(sid) != item.binding:
                diagnostics.append(RegistryDiagnostic(sid, "", "MCP discovery unavailable"))
            else:
                live[sid] = item
                diagnostics.extend(item.diagnostics)
        manager = ConnectorManager(live, diagnostics)
        yield manager
    finally:
        if manager is not None:
            manager._closed = True
        release.set()
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=3)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
