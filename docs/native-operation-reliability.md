# Native operation reliability (0.19.0)

## Reproduction

On 0.18.9, a user explicitly invoked a currently reviewed MCP publish tool
with a complete JSON argument object. The operation contract identified the
tool, Qwen4 finished with zero calls, and the workspace remained checked but
unpublished. A separate stale check-tool grant previously blocked validation;
the provider's error was returned but was not shown in the answer.

## Invocation

For a single operation with known arguments, use:

```text
Invoke the native TOOL_NAME tool with exactly these arguments: {"argument":"value"}
```

The exact form resolves only one currently reviewed tool (or its exact alias
shown in Tools), validates the JSON against the reviewed schema and enters the
same checkpointed dispatch, approval, claim, receipt and job monitor as a
model-selected call. It does not grant permissions, bypass approval, invent
arguments, or execute a second operation. Malformed or ambiguous invocations
fail closed. A stale tool review must be renewed by the operator.

Natural-language single named requests that reach assessment with no native
attempt can use a structured argument planner; that planner sees only the
current request and one reviewed schema. Its values must be explicitly
present in the request and match the schema. Ambiguity is returned as a
clarification, not a guessed action. Multi-tool conversation and planning
continue through the existing native model loop.

Provider errors appear as bounded, redacted diagnostics in exact reports,
general failure summaries, and approval cards. Completion of an approval
record does not mean the provider succeeded. A repeated identical mutation
after rejection or known error is not reapproved blindly within the same run;
a provider prerequisite must change before a failed call is reconsidered.
Unknown outcomes still use the existing no-replay ledger. Provider-specific
workflow gates are not replaced by the generic orchestration layer.

The development prompt explicitly requires preservation of failing acceptance
assertions and a documented reason for changed requirements/tests. This is an
agent policy, not a semantic proof that an arbitrary test has not been weakened.
Independent acceptance test fixtures remain necessary.

## Gates

- Exact user request, missing/stale review, ambiguous names and invalid JSON/schema.
- Checkpointed approval, rejection, provider error, success and asynchronous
  monitor at the actual graph/ledger seam.
- Actual isolated Qwen4 + Developer BOX: checked digest, publish PR, CI proof,
  merge, healthy release, rollback, rejected mutation, provider error, stale
  grant diagnostics. No production deployment until the live gate passes.
