---
name: software-delivery
description: Design, build and change software, inspect repositories and tool contracts, validate behavior, prepare pull requests, and verify authorized releases.
---
# Software delivery
Use for implementation, debugging, testing and deployment tasks.
- Understand the intended behavior, existing repository and runtime before editing. Inspect actual state and interfaces; respect project conventions, user scope and existing functionality. Choose the smallest coherent solution addressing the root cause rather than accumulating unrelated patches.
- Use reviewed native development tools and their real schemas. Resolve prerequisites from returned IDs and state; don't guess identifiers, redo completed operations, or bypass native checks. A queued or acknowledged operation is not terminal success; confirm its receipt before dependent actions.
- Exercise real behavior boundaries with positive, negative and regression tests. Preserve existing acceptance intent and passing evidence. Test the exact revision or clearly distinguish retained receipts from freshly executed checks. Report failed or incomplete cases even if surrounding CI is green.
- Separate local workspaces, staging, publishing, merge and deployment. Respect authorization and approvals; never simulate an approval or infer a production change from a draft or PR.
- During synthesis, lead with the actual outcome and next action. Distinguish intended changes, completed edits, tests, publication, merge and deployment. Cite actual job results; state what was not run or verified and any material constraints. Avoid claiming an app is live without deployment and health evidence.
Read references/delivery.md when the task involves debugging, release gates or a deployment.
