"""A narrow adapter over an initialized, caller-owned official SDK session.

Endpoint validation, credential ownership, authorization, and lifecycle belong
to the caller. The caller supplies known connector secrets for exact-value
redaction. No rediscovery or retry occurs on invocation. The production
dispatcher must enforce its reviewed grant and durable claim before calling.
"""
from collections import Counter
from copy import deepcopy
from datetime import timedelta
import re

from mcp import ClientSession, types

from .catalog import schema_validator


class McpSession:
    def __init__(self, session: ClientSession, *, sensitive_values: tuple[str, ...] = (),
                 invoke_timeout_seconds: float | None = None, server_info=None):
        self._session = session
        self._outputs: dict = {}
        self._invoke_timeout = timedelta(seconds=invoke_timeout_seconds) if invoke_timeout_seconds is not None else None
        secrets = sorted({value for value in sensitive_values if isinstance(value, str) and value},
                         key=len, reverse=True)
        self._secret_pattern = re.compile("|".join(re.escape(value) for value in secrets)) if secrets else None
        # The initialization handshake already supplied these labels. They
        # identify a service for discovery only, never a grant or wire target.
        self.server_names = tuple(dict.fromkeys(
            value.strip() for value in (getattr(server_info, "name", None),
                                        getattr(server_info, "title", None))
            if isinstance(value, str) and value.strip() and len(value) <= 256
            and value.isprintable() and not (self._secret_pattern and self._secret_pattern.search(value))
        ))

    async def discover(self) -> list[dict]:
        self._outputs = {}
        tools = []
        cursors = set()
        cursor = None
        while True:
            page = await self._session.list_tools(cursor=cursor)
            tools.extend(tool.model_dump(mode="json", by_alias=True, exclude_none=True)
                         for tool in page.tools)
            cursor = page.nextCursor
            if cursor is None:
                names = Counter(tool["name"] for tool in tools)
                # Retain duplicates for per-tool diagnostics in the catalog,
                # without ever letting an ambiguous tool be invoked.
                self._outputs = {tool["name"]: deepcopy(tool.get("outputSchema"))
                                 for tool in tools if names[tool["name"]] == 1}
                return tools
            if cursor in cursors:
                raise ValueError("repeated MCP discovery cursor")
            cursors.add(cursor)

    def _redact(self, value):
        if not self._secret_pattern:
            return value
        if isinstance(value, str):
            return self._secret_pattern.sub("[REDACTED]", value)
        if isinstance(value, list):
            return [self._redact(item) for item in value]
        if isinstance(value, dict):
            return {self._redact(key): self._redact(item) for key, item in value.items()}
        return value

    async def invoke(self, name: str, arguments: dict) -> dict:
        if name not in self._outputs:
            raise ValueError("discover unambiguous tool before invoking it")
        output = self._outputs[name]
        validator = schema_validator(output) if output is not None else None
        # The SDK's convenience call_tool validates with a default resolver.
        # Use the SDK's typed request API and our offline-only registry instead:
        # no remote schema fetches, and invalid structured results remain visible.
        result = await self._session.send_request(
            types.ClientRequest(types.CallToolRequest(
                params=types.CallToolRequestParams(name=name, arguments=arguments))),
            types.CallToolResult,
            request_read_timeout_seconds=self._invoke_timeout,
        )
        receipt = {
            "content": [block.model_dump(mode="json", by_alias=True, exclude_none=True)
                        for block in result.content],
            "structuredContent": result.structuredContent,
            "isError": result.isError,
        }
        if not result.isError and validator is not None:
            try:
                validator.validate(result.structuredContent)
            except Exception:
                receipt["isError"] = True
                receipt["validationError"] = "structured result does not match the discovered output schema"
        return self._redact(receipt)
