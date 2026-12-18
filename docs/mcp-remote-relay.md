# Controlled remote MCP relay (v0.13 development)

This is an opt-in operator setup, not a browser-side HTTP proxy. An administrator
must review the exact external provider, its read-only token and flat tool
schemas before enabling it. CREW AI keeps its existing local HTTP transport.
The relay supports only the stateless 2026-07-28 MCP JSON response profile
(no session handshake, SSE, OAuth or multi-round interaction).

## 1. Prepare the isolated service

Use a separate unprivileged account, a pinned build of CREW AI and the runtime
dependencies in `requirements.txt`. Keep its private environment file out
of the repository and release archive (restrict to the service owner).
Provide an independently generated high-entropy bearer credential for the
local relay and a different, scoped bearer credential for the external MCP
provider. The relay must not inherit CREW AI's database path, GitHub credentials
or other unrelated secrets. Never bind the relay to a public interface.
Restrict outbound traffic to the reviewed destination IP on port 443 using
host-level egress controls; don't rely solely on application policy.
Deploy one relay per remote provider at its own unused loopback port.

Set `CREW_MCP_RELAY_CONFIG_JSON` in its private environment. This is a
non-runnable example until the operator substitutes reviewed values; neither
the URL nor schema below describes a real provider:

```json
{
  "server": {
    "id": "warehouse",
    "endpoint": "http://127.0.0.1:18091/mcp",
    "token_env": "CREW_MCP_WAREHOUSE_TOKEN",
    "tools": [
      {
        "name": "stock",
        "description": "Read stock by SKU",
        "input_schema": {
          "type": "object",
          "properties": {"sku": {"type": "string"}},
          "required": ["sku"],
          "additionalProperties": false
        },
        "read_only": true
      }
    ]
  },
  "upstream": {
    "url": "https://tools.example.com/api/mcp",
    "ipv4": "REPLACE_WITH_REVIEWED_PUBLIC_IPV4",
    "token_env": "CREW_MCP_UPSTREAM_TOKEN"
  },
  "policy_epoch": "REPLACE_WITH_32_RANDOM_LOWERCASE_HEX_DIGITS"
}
```

Set the named token environment variables separately (not in the JSON or
command-line arguments). Select a fresh random epoch for every upstream
credential identity/scope change, even when the URL and schemas are unchanged.
The service refuses private/loopback/link-local/multicast/reserved addresses,
IP-literal hostnames, non-HTTPS URLs, optional ports, URL credentials, query
strings, encoded paths, redirects and proxies. It pins one numeric public
IPv4 address; the reviewed hostname is preserved for TLS verification and
HTTP routing. Upstream CDNs or rotating addresses require an approved IP
change rather than automatic DNS fallback.

Calculate the nonsecret policy digest, then start the relay using the private
service environment:

```bash
python -m mcp_remote_relay --policy
python -m mcp_remote_relay
```

The second command binds only to 127.0.0.1 at the port in the reviewed server
entry. For deployment, use a supervised service with environment-file access
restricted to the service account, no request body logging, and a restricted
firewall. No systemd installation is performed by this repository.

## 2. Connect and review in CREW AI

Add the same server entry to `CREW_MCP_MANAGER_CATALOG_JSON` in CREW AI,
adding the printed digest as its `relay_policy` field (64 lowercase hex
characters). Do not add the upstream URL, IP or token to CREW AI's environment.
The existing combined catalog limits and project-specific grants still apply.

After the separately reviewed CREW configuration reload, go to
**Plugins → Manage MCP connections**, enter the relay bearer credential
(NOT the upstream bearer), and select Connect. Success means one or more
reviewed read-only tool schemas matched. Inspect and enable individual tools
for the project. The relay independently authenticates and filters tool
discovery before each dispatch. It blocks methods outside tools/list and
tools/call and calls with unreviewed names or invalid arguments.

## 3. Changes and disconnect

A change to the reviewed relay configuration changes its policy digest. Update
the CREW catalog only after reviewing the new policy and reload it through the
normal approval process. The relay will reject old policy headers; the
managed connector becomes disconnected when its catalog changes, and old
grants cannot be reused. Reconnect and grant the tools explicitly. Rotate the
epoch on upstream credential changes and replace the relay credential when
appropriate. Disconnect in CREW AI to revoke that managed connection; stop the
relay separately if no projects need it. This cannot cancel a read already
dispatched to the external service.

## Limitations and testing

The external provider receives validated tool arguments and its own bearer
credential. Only approve a provider trusted to handle that data and enforce
real read-only permissions: MCP annotations do not guarantee behavior.
The relay rejects exact credential strings in tool arguments and upstream results and sanitizes
transport failures; it cannot prevent a malicious provider from transforming
or encoding secrets. TLS uses standard certificate validation. The local
service token remains stored with the bounded filesystem credential protections
of the connection manager (not encryption at rest).

Requests have bounded body/response sizes, concurrency and a ten-second relay
deadline; excessive or slow calls fail rather than retry indefinitely.
Unsupported/ambiguous acknowledgement fails closed. A production smoke test
requires separate approval and actual provider credentials. Local tests
exercise the full managed registry → relay → synthetic remote path and a real
TLS fixture; they do not establish compatibility with arbitrary MCP servers.
