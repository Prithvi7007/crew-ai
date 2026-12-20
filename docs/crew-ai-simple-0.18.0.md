# CREW AI 0.18.0 — simplified private assistant

## Scope

The five primary views are Chat, Tools, Memory, Tasks and Settings. Use the existing
model provider, durable LangGraph run queue and SQLite store. New UI requests select
Engine V2 when the operator enables it and the dependencies are available. If enabled but unavailable, the browser preserves the draft rather than silently changing engines. Explicitly disabled V2 installations enter labeled V1 compatibility mode. Old clients
and stored runs retain compatibility with their recorded settings. Fresh private profile
launchers require V2; no silent engine substitution for frozen work.

- **Chat and memory:** Continue an existing conversation, refer to previous turns, use
  user-grounded project memories across chats, and manage them in Memory. Summary/recent
  context is bounded, preserves completed turns and identifies summary provenance;
  previous assistant assertions and historical tool evidence are not fresh facts.
  A current correction takes priority. Memory is not a grant to execute tools.
- **Tools:** Connect supported remote MCP services with their address and credential
  and inspect the discovered catalog; explicitly review the selected tools for the
  project. Changes to a schema or connection invalidate the corresponding review.
  Exact write requests still require approval. Failed/unknown tool executions are
  not evidence of success. The in-product CREW Development Bridge connector is
  intentionally excluded from all product connection and dispatch paths; historical receipts remain history. The old in-product Bridge acceptance option is retired.
- **Scheduled tasks:** Create a one-off, daily or weekly task with an IANA time zone,
  model and prompt. Review a draft before saving. Pause, edit, inspect run history
  or delete a schedule. The scheduler submits occurrences into the existing durable
  analysis queue; missed recurring slots coalesce and an active run blocks overlap. Changing instructions, model, or schedule cancels stale undispatched occurrences; already submitted runs keep their frozen inputs.
  A provider outage before submission retries with backoff. A dispatched or
  uncertain run is not automatically replayed. Results are saved in the app; this
  release does not send email or push notifications.
- **Two accounts:** Distinct authenticated private profiles, databases and checkpoint
  stores, with one shared inference slot. There is no public registration, shared
  multi-user database, or same-origin account switcher. Provision distinct origins
  and credentials in the new installation; do not place credentials in Git.

## Connect tools

A remote MCP server must expose a supported HTTPS streamable HTTP endpoint and
accept the supplied authentication method; a directory of MCP listings is not
itself an MCP server. Review its individual permissions before use. Local npm
stdio configurations are not executed by the web gateway. The reviewed Google
Maps package path requires a specifically provisioned isolated package worker
and a user-supplied Maps API credential; it is not a general-purpose package
installer. See the [package worker deployment instructions](mcp-package-worker.md). Other stdio packages
require a reviewed operator adapter before they can be connected.

## Acceptance and deployment

Source changes are isolated from production. Before a **fresh installation**:

1. Verify the full candidate commit, backend and JavaScript checks, and browser
   integration. Install the pinned V2 runtime in a fresh virtual environment.
2. Follow the [separate-profile setup instructions](../deploy/private-profiles.md), choose two
   private usernames/passwords and two distinct HTTPS origins or private
   loopback forwards. Set the existing inference backend and a single shared
   inference lock. Do not run the profiles on public HTTP ports.
3. Verify the accounts independently using synthetic data: authentication,
   chat recall and correction, project memory, connector credentials/grants,
   uploaded files, scheduled runs, approvals, and cross-account denial.
4. With the model connected, test a follow-up that references the previous
   answer, a contradiction/correction, and a separate chat recalling an
   explicit durable preference while excluding one-time instructions.
5. Test a connector with known read-only results, then change its connection
   revision and confirm re-review. Confirm a write requires the exact approval.
   Provision and validate the isolated Maps worker separately before testing a
   real Maps call. No external API credentials are included.
6. Create a one-time test task due in a few minutes, observe its durable result,
   restart the application during a synthetic offline task, and verify no
   duplicate runs. Check the two profiles' shared-model sequencing.

Keep the source revision and all prior data (if retained) outside the new
installation until the validation succeeds. A fresh install should not load
the old application’s credentials, memory, or connector grants by default.
No live inference, real external provider calls, credentials, or VPS activation
are implied by unit or simulated tests.
