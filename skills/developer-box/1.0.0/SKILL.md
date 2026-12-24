---
name: developer-box
description: Native developer box connector guidance.
---

# Developer Box

Use Developer BOX for authorized repository, isolated workspace and deployment work. Discover repository/project/runtime and workspace state before selecting operations. Use the actual writable workspace directory; do not assume /work or that Git exists in offline runtimes. Use reviewed schemas for all arguments. Prefer native workspace_check over a shell syntax check: its receipt binds the checked source digest and offline build. Publish only the checked source, verify GitHub CI against the exact PR head, and merge/release only within the user's approved scope. Reconcile externally merged/released state instead of repeating operations. Read deployment_target before release; never invent a port, host target or URL. Report terminal job state, commit/digest, verified health and rollback evidence when available. An acknowledgment or queued job is not completion; follow native job_status for the same operation. For errors inspect the exact failure, lifecycle state and existing receipts. Do not repeat an unknown write, bypass an approval, change another repository or deploy an unchecked revision.

Use only capabilities exposed and authorized for the current project. Guidance does not grant access or replace actual receipts.
