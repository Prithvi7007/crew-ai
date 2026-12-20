# Two private CREW AI profiles (reviewed fresh installation)

This is the v0.18 two-account deployment option, **not** a migration of the
single-user database into a multi-tenant database. One verified release and
its read-only code/virtual environment serve two independent FastAPI processes.
Each process retains the existing authenticated single-user application and
gets its own operating-system identity, database, graph checkpoints, uploaded
files, memory, tasks, approvals, OAuth/MCP connection records, environment, and
home/cache. No public signup, account switcher, sharing, or same-URL session
login is provided.

| Profile | OS user / group | Private state directory | App listener |
| --- | --- | --- | --- |
| primary | crew-ai-primary | /var/lib/crew-ai-primary | 127.0.0.1:8091 |
| secondary | crew-ai-secondary | /var/lib/crew-ai-secondary | 127.0.0.1:8092 |

Both profiles use the same private Betelgeuse endpoint,
`http://127.0.0.1:18080`, with the verified Qwen4 model (`qwen4:latest`). A
kernel advisory exclusive lock coordinates generation across app processes;
each profile still maintains its own task/foreground queue and private
history. A waiting local request acquires the shared slot without blocking the
event loop. A cancelled waiter or terminated process releases its own lock.
This is mutual exclusion, not global first-in-first-out scheduling; the
second account may wait behind a long run. Neither account sees the other's
job contents, IDs, queue listings, or detailed activity. Timing and shared
provider availability can still be observed indirectly. A gateway crash or cancellation
releases the file lock; only live acceptance can establish that the shared provider
also stops the disconnected generation before serving its next request.

The shared lock coordinates **CREW AI gateway** inference only. Other programs
that call Betelgeuse directly do not participate. Keep the inference provider
private, use the approved single-resident-model setup, and verify its logging
and cache policy for private prompts. Profiles are not isolation from the
system administrator or the shared model operator.

## Preflight (no production changes)

- Review the exact release SHA, its manifest and archive checksum according to
  [the release procedure](README.md).
- Inspect the actual VPS service layout and listeners. Confirm ports 8091 and
  8092 are available in the planned target and the existing private model
  tunnel serves the expected model on 18080.
- Confirm inference is idle; review the old service, backup and rollback
  plan before scheduling any cutover. Keep existing installation, user and
  database intact until separate approval. This option starts fresh databases;
  never copy old data or connector credentials into both profiles.
- Verify systemd support for `StateDirectory` and `ProtectSystem=strict`.
  Ensure these two service identities, state paths and service environment
  files do not already belong to an application. If any names or paths exist,
  stop for review rather than overwrite/reuse them automatically.
- Prepare independent usernames and long random passwords through a secure
  installation channel. Neither release artifacts nor PRs may contain them.
  HTTP Basic requires printable ASCII here; keep usernames distinct, no
  colon/space, passwords distinct and at least 8 printable characters. Use long, unique random passwords for Internet-facing deployments.

The commands below describe an **approved, manual first installation only**.
They are not executed by CI, packaging, or repository edits.

## Provision (after explicit installation approval)

Install the verified release into a root-owned, service-readable revision
directory and prepare an atomic `/opt/crew-ai/current` target during the
reviewed cutover. Services must never be able to modify the release or
virtual environment. In that revision use Python 3.12 and

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-engine-v2.txt -r requirements-embedding.txt
```

The profile launcher pins the shared loopback semantic memory service at
`127.0.0.1:18181`. Provision and verify the pinned offline CPU model and its
separate systemd unit before profile acceptance; see
[private CPU semantic memory](memory-embedding.md). If the service is temporarily
unavailable, saved-note retrieval is unavailable and dialogue history remains
available. No keyword fallback is used; this is not an acceptance pass.

As administrator, provision the system users and private groups **only** on
the intended target after the preflight above:

```sh
groupadd --system crew-ai-inference
groupadd --system crew-ai-primary
groupadd --system crew-ai-secondary
useradd --system --gid crew-ai-primary --no-create-home \
  --home-dir /var/lib/crew-ai-primary --shell /usr/sbin/nologin crew-ai-primary
useradd --system --gid crew-ai-secondary --no-create-home \
  --home-dir /var/lib/crew-ai-secondary --shell /usr/sbin/nologin crew-ai-secondary
install -d -m 0700 -o root -g root /etc/crew-ai/profiles
```

Create two private, empty service environment files, using mode 0600,
owner root and group root. Never replace existing environment files
without checking their origin and backing them up privately first. Run
these creation commands only if the paths do not yet exist.

```sh
install -m 0600 -o root -g root /dev/null /etc/crew-ai/profiles/primary.env
install -m 0600 -o root -g root /dev/null /etc/crew-ai/profiles/secondary.env
```

Edit the files securely as root (systemd EnvironmentFile syntax, not a shell
script). The configuration fields begin empty; the launcher refuses to start
until the operator securely supplies both actual values in each file:

```ini
CREW_AI_USER=
CREW_AI_PASSWORD=
# Optional: CREW_AI_ORIGIN=https://private-profile.example.invalid
```

Use the separately supplied `CREW_AI_USER` and `CREW_AI_PASSWORD` for each
account. Leave the optional origin unset for its assigned loopback port.
Do not pass passwords as command arguments, shell history, or through CI.
The existing Basic authentication requires the plaintext passwords in the
private service environment; use mode 0600 and separate identities, rather
than putting them into source, SQLite or logs. Rotate them by editing the
corresponding private file and restarting only that idle profile.

Do not import the prior single-user application's environment. If enabling
GitHub, remote MCP, package workers or Python separately, review each
profile's credentials, allowed scopes, callback origin and dedicated worker
socket/manifest. Do **not** share privileged worker sockets, a writable
package installation/cache, old Development Bridge grants, or a single
credential directory between profiles.

Install the supplied unit and tmpfiles configuration from the verified
release:

```sh
install -m 0644 -o root -g root deploy/crew-ai-profile.service.example /etc/systemd/system/crew-ai-profile@.service
install -m 0644 -o root -g root deploy/crew-ai-inference.conf /etc/tmpfiles.d/crew-ai-inference.conf
systemd-tmpfiles --create /etc/tmpfiles.d/crew-ai-inference.conf
systemctl daemon-reload
```

The state directories are created by systemd under the respective service
identities, with mode 0700 and umask 0077. Both services get supplemental
access to the model lock, not to one another's private directories. The
lock's parent is not writable by either service. Never remove or replace the
lock inode while either profile might be alive: doing so could split the
inference slot.

Start both services only when the reviewed release target is in place, their
ports are free, and the old service has been stopped in a separately
approved idle cutover:

```sh
systemctl start crew-ai-profile@primary.service crew-ai-profile@secondary.service
```

Leave the old service disabled if its listener conflicts with the new primary
profile. Do not enable the new units at boot until verification below passes.

## Access and verification

First use private SSH local port forwarding (with the assigned local port),
or separately reviewed HTTPS routing. Do not expose the gateway or provider
listeners to the network. For a target hostname/address previously approved,
the SSH command shape is

```sh
ssh -N -L 8091:127.0.0.1:8091 -L 8092:127.0.0.1:8092 <approved-host>
```

Open `http://127.0.0.1:8091` and `http://127.0.0.1:8092` respectively, preferably
in separate browser profiles. Supply each account's credentials when the
browser asks. Basic authentication is browser-managed; there is no reliable
application logout. A distinct private browser profile or closing its private
windows avoids cached credentials from a different user.

If adding HTTPS, use **different exact origins** (prefer two hostnames) and
set `CREW_AI_ORIGIN` separately to those origins. Each trusted proxy must
route every app/API/asset path to the corresponding loopback backend, preserve
the Authorization header, never cache responses, and avoid cross-profile
cookies. Do not route both profiles through paths on the same origin or expose
the shared model endpoint. Verify login and GitHub OAuth callbacks under the
intended hostname; routing and public DNS are separate reviewed steps.

Before enabling boot startup:

1. Check that each service has a different OS uid and private 0700 state
   directory, and that the only shared writable inode is the model lock.
2. Authenticate at both origins, check `/api/status` for the expected revision,
   provider and version, and discover the expected Qwen4 model.
3. Send private test chats in each account; verify each can reload only its own
   history. Test that the other account's credentials are rejected and that
   guessing its saved conversation/file/run IDs is denied.
4. Exercise concurrent inference (including one scheduled or durable run):
   the second profile must wait or start only after the first releases the
   shared slot. Cancel a queued request and verify subsequent generation works.
   Verify the provider has actually aborted disconnected/cancelled generation
   before starting new generation. Exercise restart/recovery; verify checkpoint and task history remain
   separate and each account's model failure is reported appropriately.
5. Verify separate memory, connector authorizations, task data and approval
   cards; never test a mutation against a live external provider without
   specific permission. Check there is no data/credential copy into the
   release directories.
6. Only after a successful rehearsal and explicit go-ahead, enable both
   reviewed units at boot. If verification fails, stop the new units,
   preserve their private state for investigation, and restore the previous
   approved service target/configuration with its compatible backup. Do
   not merge or delete the two state directories.

The automated `tests/test_two_account_profiles.py` covers startup settings,
shared lock exclusion/cancellation, independent authenticated application
processes and database/credential isolation with fixtures. It does not
establish actual host permissions, proxy configuration, live inference
concurrency or a completed deployment. Those remain mandatory installation
acceptance checks.
