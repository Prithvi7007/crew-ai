# Private CREW Development Bridge integration (v0.13 development)

This adapter specifically supports the existing `crew-dev-bridge` FastMCP
listener at `http://127.0.0.1:8777/mcp`. No arbitrary upstream can be supplied.
It is not a generic legacy MCP or write-tool proxy. It must run on the host
that already exposes the private loopback listener.

## Reviewed contract

The source at
[26cacb229313053c116643fc74adb7092791c481](https://github.com/Prithvi7007/crew-dev-bridge/tree/26cacb229313053c116643fc74adb7092791c481)
uses FastMCP 1.x with stateless HTTP and JSON responses. Its functions do not
declare read-only annotations, so the adapter recognizes only four reviewed
operations by exact name and expected simple argument signature:

| Tool | Effect |
| --- | --- |
| crew_repo_status | Branch, revision, changes, fingerprint |
| crew_read_file | UTF-8 source file and SHA-256 |
| crew_diff | Bounded working-tree diff |
| crew_check_status | Result of an existing check job |

The adapter negotiates 2025-11-25, 2025-06-18 or 2025-03-26, sends initialized,
requires the expected bridge server name and tools capability, then lists
tools. It accepts only matching reviewed signatures (SDK titles/descriptions
are ignored; defaults, types and required arguments are checked). It never
trusts a remote description as a read-only grant. Before every call it repeats
the handshake and discovery in the same HTTP client. It checks response IDs,
rejects redirects, sessions, SSE and oversize responses, and makes no
automatic retries. It offers these tools using the existing managed MCP
schema/grant framework, with one explicit repository supplied by configuration.

Actual wire compatibility depends on the deployed bridge version and generated
SDK schemas. The reviewed revision is **an operator attestation**, not a
cryptographic measurement of the running container. Verify its image/source
provenance independently and inspect the live schema in a read-only preflight
before enabling access. Live ChatGPT bridge status confirmed the existing tool
was responding; it does not prove the adapter has been deployed or tested live.

## 1. Configure an isolated adapter

Run with a separate unprivileged account, the reviewed CREW AI source and the
existing runtime requirements. Use a private environment file separate from
the application and Bridge's secret files. Keep the existing port 8777
loopback-only. The existing bridge has no independent upstream bearer
authentication; local processes that can access it may have access to powerful
tools. This adapter restricts what CREW AI can send through it, not other
processes already allowed to access port 8777. Do not publicly expose either
listener, do not mount Bridge credentials, production data or Docker sockets
into the adapter, and retain the existing host access controls.

Example nonsecret `CREW_MCP_BRIDGE_CONFIG_JSON` (replace the epoch with fresh
32 lowercase hexadecimal characters and verify the source revision matches
the deployed reviewed image):

```json
{
  "id": "development-bridge",
  "port": 18092,
  "token_env": "CREW_MCP_BRIDGE_TOKEN",
  "repository": "crew_games",
  "tools": ["crew_repo_status", "crew_read_file", "crew_diff", "crew_check_status"],
  "reviewed_bridge_revision": "26cacb229313053c116643fc74adb7092791c481",
  "policy_epoch": "REPLACE_WITH_32_RANDOM_LOWERCASE_HEX_DIGITS"
}
```

Use a separately generated high-entropy bearer secret as
`CREW_MCP_BRIDGE_TOKEN` in the adapter's private environment, never in JSON or
the command line. The bearer is not forwarded to the bridge. For `repository`,
choose exactly one of `crew_games`, `crew-dev-bridge`, `wedding`,
`career-intelligence`, or `bolt-ai` **after reviewing access**. The current
Bridge source excludes `crew-ai`; do not assume it can modify or read that
repository. The adapter does not modify the Bridge service or its checkout.
Its allowed tool list may be any nonempty subset of the four operations.

Generate the nonsecret managed catalog:

```bash
python -m mcp_bridge_adapter --catalog
```

Start the separate adapter (using the same private environment) only after
reviewing its port and service policy:

```bash
python -m mcp_bridge_adapter
```

The adapter binds only to 127.0.0.1 on the selected port and disables request
access logging and proxy headers. No service install or production change is
automated here.

## 2. Connect and selectively grant

Include the generated server entry in the reviewed
`CREW_MCP_MANAGER_CATALOG_JSON` instead of hand-editing its tool names/schemas.
After the separate configuration reload, open **Plugins → Manage MCP
connections**, enter the adapter bearer, test the connection, then enable
only the desired tools in the relevant project. No automatic project grant
is created. The adapter compares the policy header to the generated digest
and injects the chosen repository. A new repository, reviewed image revision,
tool list or epoch produces a new catalog/grant policy. For a changed upstream
implementation or credential replacement, review and rotate the epoch and
reconnect; disconnect revokes that managed connection. In-flight reads cannot
be recalled.

## 3. Safety and acceptance

The Bridge validates source paths, and the adapter additionally rejects hidden,
traversal, empty, common secret and private-key/database paths. This is not
secret detection: source, test output and diffs can contain sensitive data or
untrusted text, and the Bridge reads the **active development checkout**, not
necessarily main. Only grant access to reviewed repositories. Existing
bounded transport and evidence limits apply; a large source/diff may be
rejected instead of returning misleading partial evidence. No write/test
queue/maintenance/release/VPS-terminal tool can be invoked through this adapter.

For staging, verify the running image provenance and its loopback binding,
inspect the legacy handshake and discovery through the isolated adapter, then
enable only a disposable project's status grant and require a live Qwen4 tool
receipt. Check that write tools and repository overrides are denied and that
disconnect stops dispatch. Do not use a live production project or alter the
current Bridge feature branch. Production activation remains a separate
reviewed operation.


## Native MCP availability and troubleshooting

A successful direct call to the Bridge's port 8777 proves only that the Bridge
responded. CREW AI must separately have a configured adapter, authenticated
connection, a reviewed schema and an enabled project grant. Python runs
offline and must **not** be used to reach the host listener. GitHub source
reads also do not verify a live MCP connection.

The composer Tools panel now reports the current project's native MCP
availability. A connected credential is not a successful tool receipt.
Approved project tools automatically refresh matching read-only discovery
after cache expiry or a CREW AI restart; discovery never creates a grant.
A frozen run also refreshes its still-authorized connector after an idle
queue/model period, and dispatch repeats the schema and authorization check.
Changed schemas, revoked grants, invalid credentials and unreachable
connectors remain fail-closed.

In Auto mode, ask CREW AI to invoke a specific reviewed MCP read tool directly.
The agent chooses from the supplied native function schemas. A direct MCP
invocation request is not satisfied by GitHub or Python output; the execution
controller requires a real MCP receipt, makes one bounded model replan if
needed and reports unverified execution if no receipt arrives. Inspect the
saved MCP source label (e.g. M1) and runtime receipt. Never infer that a tool
worked from the model's narrative alone.
