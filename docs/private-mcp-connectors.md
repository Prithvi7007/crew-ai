# Operator-approved private MCP endpoints (Engine V2)

Private hosted MCPs can use an existing, authenticated private tunnel instead
of exposing WhatsApp or another local provider to public DNS/HTTPS. The default
public HTTPS and isolated package connector policies are unchanged.

## Provision the operator boundary first

1. Verify the private MCP service, its exact endpoint, scoped bearer, schemas
   and approved tool behavior. Never expose its admin API. Use an authenticated,
   narrowly scoped tunnel (for example SSH local forwarding with a dedicated
   restricted key and pinned host key) bound only to IPv4 loopback on the CREW AI
   host. Do not make the MCP or its provider public.
2. Update **only** the intended private profile's root-controlled EnvironmentFile
   with an exact JSON array of loopback MCP URLs. Example nonsecret setting:

   ```ini
   CREW_MCP_PRIVATE_ENDPOINTS_JSON='["http://127.0.0.1:18942/mcp"]'
   ```

   Each URL must be exactly HTTP, 127.0.0.1, a numbered nonreserved port, and
   /mcp. No DNS, nonloopback addresses, URL credentials, query, fragment,
   arbitrary path, wildcard or alias. Max eight endpoints. The known CREW AI,
   Development Bridge, inference and embedding ports are reserved.
   Malformed/duplicate entries fail closed. Do not place credentials in this
   variable. Leave it unset on other profiles.
3. Reload only that idle profile using the normal reviewed release/config
   process. In Plugins, connect the exact URL with a distinct private bearer
   (at least 32 printable non-whitespace ASCII characters). The bearer lives in
   the private profile's connection directory, never in source or a URL.
4. In Engine V2, review each discovered tool contract for the intended project.
   The existing engine's risk classification and durable approval/claim/receipt
   pipeline remains mandatory. Non-read tools require exact approval. Private
   loopback connectors cannot be enabled through the legacy V1 grant API.
5. Validate actual SDK initialization, tool discovery, pre-dispatch grant
   validation, no alternate target, invalid credentials, secondary-profile
   absence and actual provider receipts. For write-capable providers, approve
   only the precisely described test recipient, text, attachment and timing;
   never automatically replay ambiguous actions.

## Removal and limitations

Disconnect, revoke grants and rotate the credential when retiring or changing
an endpoint/identity. Remove its operator allowlist entry and stop the tunnel.
The allowlist is checked during storage load and each private transport request;
a removed entry prevents new dispatches. It cannot undo an already dispatched
provider effect. A local service at that exact port is trusted to implement the
MCP and validate its distinct bearer. Do not point the allowlist at general
HTTP applications or reuse the port for a different service without revoking
the old connection and rotating credentials.

The operator must separately prove tunnel ownership/process identity, firewall
and host access, actual credential enforcement, private profile isolation,
production provider behavior and Qwen4 Standard/Smart acceptance. The automated
tests exercise real SDK sessions, exact matching, private token requirement,
legacy review rejection, profile-specific state and transport redirect/revocation
checks; they do not certify those live deployment conditions.
