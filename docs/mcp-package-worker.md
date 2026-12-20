# Opt-in packaged MCP worker: Google Maps

The app recognizes the standard CabLate Google Maps stdio client configuration.
This is a **configuration import**, not a terminal or package installer:

```json
{
  "mcpServers": {
    "google-maps": {
      "command": "npx",
      "args": ["-y", "@cablate/mcp-google-map", "--stdio"],
      "env": {
        "GOOGLE_MAPS_API_KEY": "YOUR_API_KEY"
      }
    }
  }
}
```

Use a real, restricted Google Maps Platform key in the app, not the example
placeholder. An exact reviewed numeric version suffix is optional in the pasted
configuration; the actual connector always resolves to the reviewed operator
pin, never to an npm tag or newest version. Unsupported packages, multiple
servers, additional env variables, shell commands, custom flags and alternate
executables are rejected. The gateway does not run npm, npx, node, shell,
containers, or user-supplied command lines. The imported credential stays in
the existing profile-owned direct connection credential store and is not
returned by preview or UI connector details. Tools must still be discovered
and explicitly reviewed/enabled for the current project. A changed package
version or artifact digest invalidates the connection; disconnect, reconnect
and review the changed catalog. Preview checks configuration and locally
provisioned pin/socket metadata; it is not evidence of a live response.

## Operator-only provisioning; no automatic install

The first version is deliberately opt-in. With no reviewed worker installed for
the current account, the app reports that it is not provisioned. It does not
fall back to a shell, open endpoint, shared worker, or an unreviewed download.
This capability requires a separate reviewed host change; a green app check
does not install or activate it.

The supplied [example socket](../deploy/package-worker/crew-ai-maps-primary.socket.example)
and [example service](../deploy/package-worker/crew-ai-maps-primary.service.example)
are not installed automatically. They are templates for a Linux systemd host.
The service source example is named without an at sign; install its reviewed
copy as `crew-ai-maps-primary@.service` (the socket activation template).
The primary and secondary app processes are separate Unix users; provision a
different worker UID, socket group, immutable jail, manifest and restricted
network policy for each account that needs this connector. Do not share one
worker UID or mount any gateway credential, chat database, app tree, user home,
container daemon socket, host runtime directory or VPS service socket into the
worker jail. Legacy single-account deployments select the primary profile;
an unrecognized profile is never aliased to primary.

1. Review and select an exact release of the
   [package source](https://github.com/cablate/mcp-google-map) and its
   [npm artifact](https://www.npmjs.com/package/@cablate/mcp-google-map).
   Verify package integrity and lock the complete dependency graph. Build an
   immutable minimal runtime image/jail in a disposable **non-root** staging
   environment. Review dependencies and install without lifecycle scripts
   (for a reviewed npm lockfile, use `npm ci --ignore-scripts --omit=dev` during
   staging). Do not install packages as root, from a user-submitted config,
   at app startup or during a chat. Stage a reviewed Node runtime, Python
   standard library/runtime, required shared libraries, TLS CA data, and
   restricted resolver configuration. Verify the installed package's
   `package.json` version/name and CLI entrypoint. Digest the final immutable
   build artifact and retain its reviewed manifest and lockfile.
2. Provision a dedicated non-root worker account (e.g. `crew-maps-primary`)
   distinct from the gateway account and its other profile's worker. The
   gateway needs no Docker group, sudo, systemd control or container privilege.
   The jail's root, package and dependency files must be owned by root and
   not writable by either gateway or worker. Set the service RootDirectory
   to that profile's independent immutable jail; for the provided template
   this is `/opt/crew-ai-package-jails/primary`. In the jail install
   [worker.py](../deploy/package-worker/worker.py) at
   `/opt/crew-maps/worker.py`; the worker only launches
   `/usr/bin/node /opt/crew-maps/node_modules/@cablate/mcp-google-map/dist/cli.js --stdio`.
   Place a root-owned read-only `/opt/crew-maps/pin.json` in the jail
   containing exactly `package`, `version`, and `artifact_sha256` from the
   reviewed staging artifact. Ensure the jail has a private temporary
   directory and no host app, data or credential mounts.
3. Outside the jail, provision a root-owned, non-writable by gateway/worker
   directory `/etc/crew-ai/package-workers` and profile manifest
   `primary.json` or `secondary.json`. Its exact shape is:

   ```json
   {
     "profile": "primary",
     "package": "@cablate/mcp-google-map",
     "version": "0.0.69",
     "artifact_sha256": "REPLACE_WITH_64_LOWERCASE_HEX_DIGEST",
     "app_uid": 12345
   }
   ```

   The version and numeric UID above are examples, not selected/approved
   package or host parameters. Replace the digest with the **actual** reviewed
   artifact digest and UID with that profile gateway's numeric UID. The
   manifest pin must match the jail's pin. Root-own all ancestor directories;
   the manifest must be a regular non-symlink file, mode 0644 or 0640 with
   a suitable profile gateway group. The socket path is fixed at
   `/run/crew-ai-package-workers/{profile}.sock` with root-owned,
   non-writable ancestor directories.
4. Review the unit templates with the actual host's systemd version and
   confinement policy. The socket must be root-owned, mode 0660, group
   uniquely authorized to connect that profile's gateway. Do not grant
   worker accounts access to other app sockets. The gateway verifies both
   socket metadata and the actual root listener peer credentials before
   sending the key. The separate socket-activated service runs as the
   profile's dedicated worker UID in its immutable root directory
   with no capabilities, no new privileges, private temp/device/IPC,
   restricted address families, kernel protection, memory/task/CPU/file
   limits, and a 15-minute service lifetime; the worker also terminates
   its process group on socket closure or EOF.
5. **Networking is deny-all by default.** The sample unit's
   `IPAddressDeny=any` must remain until a host-approved narrow outbound
   policy permits only the reviewed Google API traffic and necessary resolver
   traffic. Google API destination addresses can change; use an enforceable
   destination allowlist or a separately reviewed egress gateway, not a
   blanket internet/host-network exception. Verify denials to loopback,
   private networks, the app/Bridge, metadata service, other account,
   container host and unrelated domains from within the actual jail.
   If those denials cannot be established, keep the worker disabled.
   Check that the host actually enforces systemd socket/service isolation
   and IP filters; unsupported namespace or cgroup/BPF features are a
   fail-closed rollout blocker, not a reason to remove the safeguards.
6. Verify the pin, real worker UID, jail isolation, cgroup process cleanup,
   key redaction, per-profile socket access denial, wrong-pin rejection and
   network restrictions before enabling the socket. Test stdio initialization,
   discovery, explicit project grant, one approved Maps request and key
   rotation/disconnect, with a restricted billing-enabled test key. Google
   API enablement, quotas, charges and data attribution/storage restrictions
   remain the operator's responsibility.

## Boundaries and evidence

- The app accepts only a single allowlisted package configuration, recognized
  without executing it. The manifest and socket are profile-bound and
  independently checked before tool dispatch. Exact package/version/artifact
  identity is part of the connector endpoint bound into the existing review.
- Only the map credential and safe runtime variables are passed into the
  fixed package process. It receives no gateway environment or application
  files. Child stderr is discarded, protocol errors use generic diagnostics,
  and matching credential strings are redacted from call receipts. A
  third-party package can still deliberately transform/exfiltrate data or
  misuse its allowed external API; isolation and review are both required.
- Requests are capped at 64 KiB, responses at 256 KiB per newline-framed
  message, with cumulative session byte budgets, bounded timeouts and a
  finite worker lifetime. Server-driven requests are not accepted. Normal
  connector tool count/pagination/schema review and durable dispatch rules
  continue to apply. A provider result is not independent verification.
- Current source tests exercise configuration rejection, pin identity,
  transport bounds, unauthorized peer denial, stdio-compatible SDK/legacy
  framing via a fake session and worker forwarding. They do not establish
  installation, real process confinement, npm supply-chain integrity, real
  package/Google Maps compatibility or live service readiness. Operator
  preinstallation and a live isolated-worker readiness check are required.
